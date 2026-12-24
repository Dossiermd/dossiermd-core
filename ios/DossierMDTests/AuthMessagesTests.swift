import XCTest
@testable import DossierMD

// TWIN: tests/fixtures/password_policy_errors.json ↔ web/src/lib/authMessages.test.ts
// ↔ Android ui/AuthMessagesTest.kt.
final class AuthMessagesTests: XCTestCase {
    func testStrictSigninCodeSharedFixtures() throws {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "auth_messages_v1", withExtension: "json"))
        let object = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
        for row in try XCTUnwrap(object["signinCodeCases"] as? [[String: Any]]) {
            XCTAssertEqual(AuthMessages.normalizeSigninCode(try XCTUnwrap(row["input"] as? String)), row["code"] as? String, "\(row)")
        }
    }

    @MainActor func testPriorSigninCodeResetHasItsOwnWaitAndPreservesOrdinaryDeadline() {
        let retries = AuthRetryState()
        let ordinary = ApiError.http(status: 429, body: "", contentType: nil, requestId: nil, retryAfterSeconds: 120)
            .retainingAuthRetry(AuthRetry(retryAfterSeconds: 120, deadlineEpochSeconds: 1120, afterDate: false))
        retries.record("reset", ordinary, now: 1000)
        let protected = AuthMessages.resetRequestAction("00000-00000-00000-00000-000001")
        XCTAssertEqual(AuthMessages.resetRequestAction(""), "reset")
        XCTAssertEqual(AuthMessages.resetRequestAction("not a code"), "reset")
        XCTAssertEqual(protected, "resetOwner")
        XCTAssertFalse(retries.canRetry("reset", 1001))
        XCTAssertTrue(retries.canRetry(protected, 1001), "valid prior inbox evidence bypasses the anonymous reset wait")
        retries.clear(protected)
        XCTAssertEqual(retries.retry("reset")?.deadlineEpochSeconds, 1120, "protected success must not erase the anonymous wait")
        XCTAssertFalse(retries.canRetry("reset", 1119))
    }

    @MainActor func testProtectedRefusalCannotShortenExistingActionWait() {
        let state = AuthRetryState()
        let ordinary = ApiError.http(status: 429, body: "", contentType: nil, requestId: nil, retryAfterSeconds: 120)
            .retainingAuthRetry(AuthRetry(retryAfterSeconds: 120, deadlineEpochSeconds: 1120, afterDate: false))
        let protected = ApiError.http(status: 429, body: "", contentType: nil, requestId: nil, retryAfterSeconds: 5)
            .retainingAuthRetry(AuthRetry(retryAfterSeconds: 5, deadlineEpochSeconds: 1006, afterDate: false))
        state.record("signin", ordinary, now: 1000)
        state.record("signin", protected, now: 1001)
        XCTAssertEqual(state.retry("signin")?.deadlineEpochSeconds, 1120)
        XCTAssertFalse(state.canRetry("signin", 1006))
        XCTAssertTrue(state.canRetry("signin", 1120))
        XCTAssertTrue(state.canRetry("reset", 1001))
    }

    func testSharedCopyAndAllPolicyFields() {
        XCTAssertEqual(AuthMessages.PASSWORD_HINT, "Use at least 12 characters. Several unrelated words work well. Avoid common passwords and personal details.")
        let predictable = "Choose a less predictable password. Avoid common passwords, your name, your email address and DossierMD."
        XCTAssertEqual(AuthMessages.PASSWORD_PREDICTABLE_MESSAGE, predictable)
        XCTAssertEqual(AuthMessages.PASSWORD_LENGTH_MESSAGE, "Use 12 to 256 characters.")
        for code in ["password_too_common", "password_contains_context", "password_length"] {
            for field in ["password", "new_password"] {
                let issue = AuthMessages.passwordPolicyError(422, ["code": code, "field": field, "message": "Untrusted server copy"])
                XCTAssertEqual(issue?.field, field)
                XCTAssertEqual(issue?.message, code == "password_length" ? "Use 12 to 256 characters." : predictable)
            }
        }
    }

    func testNonPolicyAndMalformedDetailsAreIgnored() {
        for status in [400, 401, 403, 429, 503] {
            XCTAssertNil(AuthMessages.passwordPolicyError(status, ["code": "password_length", "field": "new_password"]))
        }
        let details: [Any?] = [
            [["loc": ["body", "password"], "msg": "too short", "type": "string_too_short"]],
            ["code": "unknown", "field": "password"],
            ["code": "password_length", "field": "current_password"],
            ["code": "account_policy_changed", "message": "Review and confirm again."],
            "Use 12 to 256 characters.", nil, [:] as [String: String], true, 42, [] as [String],
            ["code": ["password_length"], "field": "password"] as [String: Any],
            ["code": "password_length", "field": 12] as [String: Any],
            ["code": "password_length"], ["field": "password"],
            ["code": NSNull(), "field": "password"] as [String: Any],
        ]
        for detail in details { XCTAssertNil(AuthMessages.passwordPolicyError(422, detail)) }
    }

    func testPolicy422DoesNotBlameTheCurrentPassword() {
        let error = ApiError.http(status: 422,
            body: #"{"detail":{"code":"password_contains_context","field":"new_password","message":"untrusted"}}"#,
            contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
        XCTAssertEqual(changePasswordFailureMessage(error), AuthMessages.PASSWORD_PREDICTABLE_MESSAGE)
        XCTAssertNil(AuthMessages.passwordPolicyError(ApiError.http(status: 422, body: "not JSON", contentType: nil, requestId: nil, retryAfterSeconds: nil)))
    }

    func testRequiredAndInvalidFactorsUseTheServerDetail() throws {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "auth_messages_v1", withExtension: "json"))
        let object = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
        for row in try XCTUnwrap(object["reauthFactorCases"] as? [[String: Any]]) {
            let body = try JSONSerialization.data(withJSONObject: ["detail": try XCTUnwrap(row["detail"])])
            let failure = ApiError.http(status: try XCTUnwrap(row["status"] as? Int),
                body: String(decoding: body, as: UTF8.self), contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
            XCTAssertEqual(reauthFactorMessage(failure), row["copy"] as? String, "\(row)")
            // A factor refusal never ends the session; the fixture's 403 row is there to prove the
            // factor copy stays 400-only, and DossierMD's own 403 still ends a session.
            XCTAssertEqual(OfflinePolicy.isSessionRejected(failure), row["status"] as? Int == 403, "\(row)")
        }
    }

    func testFixtureCopyAndDeadlines() throws {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "auth_messages_v1", withExtension: "json"))
        let object = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
        let now = try XCTUnwrap(object["now"] as? Double)
        for row in try XCTUnwrap(object["cases"] as? [[String: Any]]) {
            let retry = parseAuthRetry(row["header"] as? String, row["date"] as? String, now)
            XCTAssertEqual(try XCTUnwrap(row["seconds"] as? Double), retry.retryAfterSeconds, "\(row)")
            XCTAssertEqual(now + retry.retryAfterSeconds, retry.deadlineEpochSeconds)
            XCTAssertEqual(row["copy"] as? String, authWaitMessage(retry, "FORMATTED_DEADLINE"))
        }
        for row in try XCTUnwrap(object["remainingCases"] as? [[String: Any]]) {
            let remaining = try XCTUnwrap(row["remaining"] as? Double)
            let retry = AuthRetry(retryAfterSeconds: remaining, deadlineEpochSeconds: now + remaining, afterDate: false)
            XCTAssertEqual(retry.remaining(at: now).retryAfterSeconds, row["seconds"] as? Double)
        }
        let previous = (DateFormatPrefs.dateStyle, DateFormatPrefs.timeStyle, DateFormatPrefs.timeZone)
        defer {
            DateFormatPrefs.dateStyle = previous.0; DateFormatPrefs.timeStyle = previous.1
            DateFormatPrefs.timeZone = previous.2
        }
        for row in try XCTUnwrap(object["dateCases"] as? [[String: Any]]) {
            DateFormatPrefs.dateStyle = row["dateFormat"] as? String ?? "auto"
            DateFormatPrefs.timeStyle = row["timeFormat"] as? String == "24h" ? "h24" : "h12"
            DateFormatPrefs.timeZone = row["zone"] as? String
            XCTAssertEqual(formatAuthDeadline(try XCTUnwrap(row["epoch"] as? Double)), row["formatted"] as? String)
        }
        let constants = try XCTUnwrap(object["constants"] as? [String: String])
        XCTAssertEqual(constants, ["INVALID_SIGNIN": INVALID_SIGNIN, "EMAIL_ALTERNATIVE": EMAIL_ALTERNATIVE,
            "EMAIL_LINK_REQUESTED": EMAIL_LINK_REQUESTED, "PASSKEY_CANCELLED": PASSKEY_CANCELLED,
            "SECURITY_STORE_UNAVAILABLE": SECURITY_STORE_UNAVAILABLE, "RESET_INVALID": RESET_INVALID,
            "TOTP_USED": TOTP_USED,
            "SESSION_REUSE_TITLE": SESSION_REUSE_TITLE,
            "SESSION_REUSE_NOTICE": SESSION_REUSE_NOTICE,
            "TWOFA_ENABLED_TITLE": TWOFA_ENABLED_TITLE,
            "TWOFA_ENABLED_NOTICE": TWOFA_ENABLED_NOTICE,
            "TWOFA_DISABLED_TITLE": TWOFA_DISABLED_TITLE,
            "TWOFA_DISABLED_NOTICE": TWOFA_DISABLED_NOTICE,
            "TWOFA_REISSUE_TITLE": TWOFA_REISSUE_TITLE,
            "TWOFA_RECOVERY_REISSUE": TWOFA_RECOVERY_REISSUE,
            "REFRESH_SUPERSEDED": REFRESH_SUPERSEDED,
            "RECOVERY_SAVED_LABEL": RECOVERY_SAVED_LABEL,
            "RECOVERY_FINISH": RECOVERY_FINISH,
            "RECOVERY_REPLACED": RECOVERY_REPLACED,
            "RECOVERY_ACK_RETRY": RECOVERY_ACK_RETRY,
            "RECOVERY_NOT_SHOWN": RECOVERY_NOT_SHOWN,
            "CHANGE_NOT_SAVED": CHANGE_NOT_SAVED,
            "SECRET_KEY_UNCONFIRMED": SECRET_KEY_UNCONFIRMED,
            "SECRET_KEY_SAVED": SECRET_KEY_SAVED,
            "RECOVERY_REISSUE_WARNING": RECOVERY_REISSUE_WARNING,
            "RECOVERY_GET_NEW": RECOVERY_GET_NEW,
            "LINK_CHECKS_UNAVAILABLE": LINK_CHECKS_UNAVAILABLE,
            "PASSKEY_FACTOR_UNAVAILABLE": PASSKEY_FACTOR_UNAVAILABLE,
            "PASSKEY_FACTOR_CANCELLED": PASSKEY_FACTOR_CANCELLED,
            "PASSKEY_REQUIRED": PASSKEY_REQUIRED,
            "RESET_HOLD_PROOF_REQUIRED": RESET_HOLD_PROOF_REQUIRED,
            "RESET_HOLD_PASSKEY_TOO_NEW": RESET_HOLD_PASSKEY_TOO_NEW,
            "REAUTH_WRONG_PASSWORD": REAUTH_WRONG_PASSWORD,
            "DEVICE_CLOCK_WRONG": DEVICE_CLOCK_WRONG])
        for row in try XCTUnwrap(object["resetHoldNoticeCases"] as? [[String: Any]]) {
            let notice = resetHoldNotice(row["kind"] as? String, row["banner"] as? String)
            XCTAssertEqual(notice.title, row["title"] as? String, "\(row)")
            XCTAssertEqual(notice.body, row["body"] as? String, "\(row)")
        }
        for row in try XCTUnwrap(object["deviceClockCases"] as? [[String: Any]]) {
            let now = try XCTUnwrap(row["now"] as? NSNumber).int64Value
            let issued = try XCTUnwrap(row["issued_at"] as? NSNumber).int64Value
            let expires = try XCTUnwrap(row["expires_at"] as? NSNumber).int64Value
            XCTAssertEqual(epochOutsideDeviceClock(now, issued, expires), row["outside"] as? Bool, "\(row)")
        }
    }

    func testStructuredErrorsKeepSafeMessagesAndHeaderWins() {
        let body = #"{"detail":{"code":"rate_limited","message":"wait","retry_after_seconds":9}}"#
        let response = HTTPURLResponse(url: URL(string: "https://example.test/")!, statusCode: 429,
            httpVersion: nil, headerFields: ["Retry-After": "120", "Content-Type": "application/json"])!
        let error = authHTTPError(response, Data(body.utf8), nowEpochSeconds: 1000)
        XCTAssertEqual(error.detail, "wait")
        XCTAssertEqual(authRetry(error, 1000)?.retryAfterSeconds, 120)
        let noHeader = HTTPURLResponse(url: URL(string: "https://example.test/")!, statusCode: 429,
            httpVersion: nil, headerFields: ["Content-Type": "application/json"])!
        XCTAssertEqual(authRetry(authHTTPError(noHeader, Data(body.utf8), nowEpochSeconds: 1000), 1000)?.retryAfterSeconds, 9)
        let badHeader = HTTPURLResponse(url: URL(string: "https://example.test/")!, statusCode: 429,
            httpVersion: nil, headerFields: ["Retry-After": "garbage"])!
        XCTAssertEqual(authRetry(authHTTPError(badHeader, Data(body.utf8), nowEpochSeconds: 1000), 1000)?.retryAfterSeconds, 60)
        XCTAssertEqual(authRetry(ApiError.http(status: 429, body: "", contentType: nil, requestId: nil, retryAfterSeconds: nil), 1000)?.retryAfterSeconds, 60)
        let validation = ApiError.http(status: 422,
            body: #"{"detail":[{"msg":"Invalid input","input":"DO-NOT-DISPLAY"}]}"#, contentType: nil, requestId: nil, retryAfterSeconds: nil)
        XCTAssertNil(validation.detail)
        let outage = ApiError.http(status: 503,
            body: #"{"detail":{"code":"security_store_unavailable","message":"internal","retry_after_seconds":900}}"#,
            contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
        XCTAssertEqual(authRetry(outage, 1000)?.retryAfterSeconds, 5)
        XCTAssertEqual(authErrorMessage(outage, 1000), SECURITY_STORE_UNAVAILABLE)
        XCTAssertEqual(authErrorMessage(URLError(.notConnectedToInternet,
            userInfo: ["AuthRetry": parseAuthRetry("120", nil, 1000)]), 1000),
            "Too many attempts. Try again in 2 minutes.")
    }

    func testStoreOutageKeepsTheRequestReferenceAndReceiptDeadline() {
        let reference = "c2959ed8-d071-45dd-970b-ad3570aeeae6"
        let response = HTTPURLResponse(url: URL(string: "https://example.test/")!, statusCode: 503,
            httpVersion: nil, headerFields: ["Content-Type": "application/json", "Retry-After": "900", "X-Request-ID": reference])!
        let body = #"{"detail":{"code":"security_store_unavailable","message":"internal","retry_after_seconds":900}}"#
        let error = authHTTPError(response, Data(body.utf8), nowEpochSeconds: 1000)
        XCTAssertEqual(error.requestId, reference)
        XCTAssertEqual(error.retryAfterSeconds, 5)
        XCTAssertEqual(authRetry(error, 1010)?.deadlineEpochSeconds, 1005)
        XCTAssertEqual(authErrorMessage(error, 1010), SECURITY_STORE_UNAVAILABLE)
        XCTAssertEqual(readFailure(error), ReadFailure(kind: .server, requestId: reference))
        XCTAssertFalse(OfflinePolicy.isSessionRejected(error))
        XCTAssertFalse(formWriteOutcomeUnknown(error))
    }

    func testRetryEnvelopePreservesHttpDetailsReferencesAndRejectionRules() {
        let reference = "c2959ed8-d071-45dd-970b-ad3570aeeae6"
        let receipt = parseAuthRetry("120", nil, 1000)
        for (status, contentType) in [(401, "application/json"), (403, "application/json"),
                                      (403, "text/html"), (429, "application/json"), (503, "application/json")] {
            let body = #"{"detail":{"code":"revoked","message":"safe message"}}"#
            let http = ApiError.http(status: status, body: body, contentType: contentType,
                requestId: reference, retryAfterSeconds: 120)
            let error = http.retainingAuthRetry(receipt)
            XCTAssertEqual(error.status, http.status)
            XCTAssertEqual(error.body, body)
            XCTAssertEqual(error.contentType, contentType)
            XCTAssertEqual(error.requestId, reference)
            XCTAssertEqual(error.retryAfterSeconds, 120)
            XCTAssertEqual(error.retryDeadlineEpochSeconds, 1120)
            XCTAssertEqual(error.detail, "safe message")
            XCTAssertEqual(error.errorDescription, http.errorDescription)
            XCTAssertEqual(OfflinePolicy.isSessionRejected(error), OfflinePolicy.isSessionRejected(http))
            XCTAssertEqual(OfflinePolicy.isApiRejection(error), OfflinePolicy.isApiRejection(http))
            XCTAssertEqual(OfflinePolicy.isUnreachable(error), OfflinePolicy.isUnreachable(http))
            XCTAssertEqual(RefreshRefusal.of(error), RefreshRefusal.of(http))
            XCTAssertEqual(readFailure(error), readFailure(http))
        }
    }

    func testAuthSecurityAdaptersShareWaitCopyAndOutageIsAKnownRefusal() {
        let limited = ApiError.http(status: 429, body: "", contentType: nil, requestId: nil, retryAfterSeconds: 120).retainingAuthRetry(AuthRetry(retryAfterSeconds: 120, deadlineEpochSeconds: Date().timeIntervalSince1970 + 120, afterDate: false))
        let expected = "Too many attempts. Try again in 2 minutes."
        XCTAssertEqual(twofaSignInFailure(limited).message, expected)
        XCTAssertEqual(twofaEnableError(limited), expected)
        XCTAssertEqual(twofaDisableError(limited), expected)
        XCTAssertEqual(changePasswordFailureMessage(limited), expected)
        XCTAssertEqual(changeEmailFailureMessage(limited), expected)
        XCTAssertEqual(reissueFailureMessage(limited), expected)
        let outage = ApiError.http(status: 503,
            body: #"{"detail":{"code":"security_store_unavailable"}}"#, contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
        XCTAssertEqual(twofaEnableError(outage), SECURITY_STORE_UNAVAILABLE)
        XCTAssertFalse(formWriteOutcomeUnknown(outage))
        XCTAssertFalse(outcomeUnknown(outage))
        XCTAssertEqual(reissueUnconfirmed([], familyId: "family", failure: outage), [])
    }

    @MainActor func testEachActionWaitsWithoutClearingOnAnEditOrAutoSubmitting() {
        let state = AuthRetryState()
        let error = ApiError.http(status: 429, body: "", contentType: nil, requestId: nil, retryAfterSeconds: 120).retainingAuthRetry(AuthRetry(retryAfterSeconds: 120, deadlineEpochSeconds: 1120, afterDate: false))
        state.record("signin", error, now: 1000)
        XCTAssertFalse(state.canRetry("signin", 1119.9))
        XCTAssertTrue(state.canRetry("reset", 1000))
        XCTAssertEqual(state.message("signin", now: 1060.1), "Too many attempts. Try again in 1 minute.")
        XCTAssertTrue(state.canRetry("signin", 1120))
        XCTAssertEqual(state.label("signin", "Sign in", now: 1120), "Retry")
        XCTAssertNotNil(state.retry("signin"), "Expiry enables an action; it never submits or clears it")
        state.clear("signin")
        XCTAssertNil(state.retry("signin"))
        state.record("confirm", error, now: 1000)
        state.changeOwner("new-user")
        XCTAssertNil(state.retry("confirm"))
    }

    @MainActor func testEveryExistingCredentialActionHasAnIndependentWait() {
        let actions = ["signin", "factor", "reset", "password", "email", "confirm", "resend",
            "verify", "setup", "enable", "disable", "check", "reissue", "createKey", "revokeKey", "close"]
        for action in actions {
            let state = AuthRetryState()
            state.record(action, ApiError.http(status: 429, body: "", contentType: nil, requestId: nil,
                retryAfterSeconds: 120).retainingAuthRetry(AuthRetry(retryAfterSeconds: 120, deadlineEpochSeconds: 1120, afterDate: false)), now: 1000)
            XCTAssertFalse(state.canRetry(action, 1119.99), action)
            XCTAssertTrue(state.canRetry(action, 1120), action)
            for alternative in actions where alternative != action {
                XCTAssertTrue(state.canRetry(alternative, 1000), "\(action) blocked \(alternative)")
            }
        }
    }

    func testLoginAndFactorWaitsUseTheCanonicalAnnouncedNotice() throws {
        let app = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD")
        let root = try String(contentsOf: app.appendingPathComponent("App/AppRoot.swift"), encoding: .utf8)
        let steps = try String(contentsOf: app.appendingPathComponent("Screens/SignInSteps.swift"), encoding: .utf8)
        for (screen, action) in [(root, "signin"), (steps, "factor")] {
            XCTAssertTrue(screen.contains("AuthRetryNotice(state: vm.authRetries, action: \"\(action)\")"))
        }
        let notice = try String(contentsOf: app.appendingPathComponent("UI/AuthRetryState.swift"), encoding: .utf8)
        XCTAssertTrue(notice.contains(".accessibilityAddTraits(.updatesFrequently)"))
        XCTAssertTrue(notice.contains(".onChange(of: text, initial: true)"))
        XCTAssertTrue(notice.contains("announce(text, overLock: overLock)"))
    }

    @MainActor func testOrdinaryRetryFailureReplacesTheNoticeWithoutLosingAnyWait() {
        let state = AuthRetryState()
        let limited = ApiError.http(status: 429, body: "", contentType: nil, requestId: nil, retryAfterSeconds: 120).retainingAuthRetry(AuthRetry(retryAfterSeconds: 120, deadlineEpochSeconds: 1120, afterDate: false))
        let factorLimited = ApiError.http(status: 429, body: "", contentType: nil, requestId: nil, retryAfterSeconds: 120).retainingAuthRetry(AuthRetry(retryAfterSeconds: 120, deadlineEpochSeconds: 1220, afterDate: false))
        state.record("signin", limited, now: 1000)
        state.record("factor", factorLimited, now: 1100)
        let signinWait = state.retry("signin")
        let factorWait = state.retry("factor")
        XCTAssertEqual(state.message("signin", now: 1120), "You can try again now.")

        state.record("signin", ApiError.http(status: 401, body: #"{"detail":"invalid credentials"}"#, contentType: nil, requestId: nil, retryAfterSeconds: nil), now: 1121)

        XCTAssertFalse(state.showsRetry("signin"), "the ordinary failure must be visible in the form")
        XCTAssertNil(state.message("signin", now: 1121), "the previous wait must not hide INVALID_SIGNIN")
        XCTAssertEqual(state.retry("signin"), signinWait, "only completion, cancellation or owner change clears the wait")
        XCTAssertTrue(state.canRetry("signin", 1121))
        XCTAssertEqual(state.retry("factor"), factorWait)
        XCTAssertTrue(state.showsRetry("factor"))
        XCTAssertFalse(state.canRetry("factor", 1121))
        XCTAssertEqual(state.message("factor", now: 1121), "Too many attempts. Try again in 2 minutes.")
        state.clear("signin")
        XCTAssertNil(state.retry("signin"))
        XCTAssertTrue(state.showsRetry("factor"), "settling one action never clears another")
    }

    func testFractionalRemainingRoundsUpAndExactlyADayIsRelative() {
        let retry = parseAuthRetry("61", nil, 1000)
        XCTAssertEqual(authWaitMessage(retry.remaining(at: 1000.9), "unused"), "Too many attempts. Try again in 2 minutes.")
        XCTAssertFalse(parseAuthRetry("86400", nil, 1000).afterDate)
        XCTAssertTrue(parseAuthRetry("86401", nil, 1000).afterDate)
    }

    func testAccountDeadlineFormattingAcrossLondonDstAndKathmandu() {
        let previous = (DateFormatPrefs.dateStyle, DateFormatPrefs.timeStyle, DateFormatPrefs.timeZone)
        defer {
            DateFormatPrefs.dateStyle = previous.0; DateFormatPrefs.timeStyle = previous.1
            DateFormatPrefs.timeZone = previous.2
        }
        DateFormatPrefs.dateStyle = "ymd"; DateFormatPrefs.timeStyle = "h24"
        let epoch = ISO8601DateFormatter().date(from: "2026-03-29T01:30:00Z")!.timeIntervalSince1970
        DateFormatPrefs.timeZone = "Europe/London"
        XCTAssertEqual(formatAuthDeadline(epoch), "2026-03-29 02:30")
        DateFormatPrefs.timeZone = "Asia/Kathmandu"
        XCTAssertEqual(formatAuthDeadline(epoch), "2026-03-29 07:15")
    }
}
