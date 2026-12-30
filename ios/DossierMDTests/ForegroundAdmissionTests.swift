import XCTest
@testable import DossierMD

/// Twin vectors: web foregroundAdmission.test.ts ↔ Android ForegroundAdmissionTest.kt.
final class ForegroundAdmissionTests: XCTestCase {
    private let now = 1_792_152_000.0

    func testBusyAndUnavailableStayDistinctAtTheSameWait() {
        for (header, duration) in [("5", "5 seconds"), ("120", "2 minutes")] {
            let busy = foregroundRetry(503, "parser_busy", header, nil, now)!
            let unavailable = foregroundRetry(503, "parser_unavailable", header, nil, now)!
            XCTAssertEqual(busy.kind, .busy)
            XCTAssertEqual(unavailable.kind, .unavailable)
            XCTAssertEqual(busy.wait, unavailable.wait)
            XCTAssertEqual(foregroundWaitMessage(busy, "unused"), "This is busy. Try again in \(duration).")
            XCTAssertEqual(foregroundWaitMessage(unavailable, "unused"), "This is temporarily unavailable. Try again in \(duration).")
            let remaining = remainingForegroundRetry(unavailable, now + 1)
            XCTAssertEqual(remaining.kind, .unavailable)
            XCTAssertEqual(remaining.wait.deadlineEpochSeconds, unavailable.wait.deadlineEpochSeconds)
        }
    }

    func testPinsTheFixedExampleSentences() {
        XCTAssertEqual(foregroundWaitMessage(foregroundRetry(503, "kdf_busy", "1", nil, now)!, "x"), "This is busy. Try again in 1 second.")
        XCTAssertEqual(foregroundWaitMessage(foregroundRetry(503, "zip_busy", "120", nil, now)!, "x"), "This is busy. Try again in 2 minutes.")
        // The catalogue typeahead's 2 s statement timeout, Retry-After: 1.
        XCTAssertEqual(foregroundWaitMessage(foregroundRetry(503, "catalogue_busy", "1", nil, now)!, "x"), "This is busy. Try again in 1 second.")
        XCTAssertEqual(foregroundWaitMessage(foregroundRetry(503, "parser_unavailable", "5", nil, now)!, "x"),
                       "This is temporarily unavailable. Try again in 5 seconds.")
    }

    func testFallbacksApplyOnlyToAbsentOrMalformedHeaders() {
        for header in [nil, "", "soon", "-3", "1.5"] as [String?] {
            XCTAssertEqual(foregroundRetry(503, "kdf_busy", header, nil, now)!.wait.retryAfterSeconds, 1)
            XCTAssertEqual(foregroundRetry(503, "parser_unavailable", header, nil, now)!.wait.retryAfterSeconds, 5)
        }
        XCTAssertEqual(foregroundRetry(503, "kdf_busy", "60", nil, now)!.wait.retryAfterSeconds, 60)
    }

    func testLongWaitsKeepTheirPrefixAndSecurityStoreKeepsItsSentence() {
        let busy = foregroundRetry(503, "kdf_busy", String(2 * 86400), nil, now)!
        XCTAssertEqual(foregroundWaitMessage(busy, "D"), "This is busy. Try again after D.")
        let store = foregroundRetry(503, "security_store_unavailable", "99", nil, now)!
        XCTAssertEqual(store.wait.retryAfterSeconds, 5)
        XCTAssertEqual(foregroundWaitMessage(store, "x"), SECURITY_STORE_UNAVAILABLE)
    }

    func testTheRestoreGateKeepsA6sSentenceAndDelay() {
        let gate = foregroundRetry(503, "restore_gate_busy", "7", nil, now)!
        XCTAssertEqual(gate.kind, .busy)
        XCTAssertEqual(gate.wait.deadlineEpochSeconds, now + 7)
        XCTAssertEqual(foregroundWaitMessage(gate, "x"), RESTORE_GATE_BUSY_MESSAGE)
        XCTAssertEqual(foregroundRetry(503, "restore_gate_busy", "Wed, 21 Oct 2026 07:28:00 GMT", nil, now)!.wait.retryAfterSeconds, 1)
    }

    func testNothingElseIsRecognized() {
        XCTAssertNil(foregroundRetry(503, "something_else", "5", nil, now))
        XCTAssertNil(foregroundRetry(503, nil, "5", nil, now))
        XCTAssertNil(foregroundRetry(429, "kdf_busy", "5", nil, now))
        XCTAssertNil(foregroundRetry(409, "extraction_not_ready", "5", nil, now))
    }

    func testARealJson503KeepsItsReceiptDeadlineAndStaysUnreachable() {
        let response = HTTPURLResponse(url: URL(string: "https://example.test/")!, statusCode: 503, httpVersion: nil,
            headerFields: ["Content-Type": "application/json", "Retry-After": "7"])!
        let error = authHTTPError(response, Data(#"{"detail":{"code":"kdf_busy","message":"Busy."}}"#.utf8),
                                  nowEpochSeconds: now)
        let retry = foregroundRetryFromError(error, now + 2)!
        XCTAssertEqual(retry.code, "kdf_busy")
        XCTAssertEqual(retry.wait.deadlineEpochSeconds, now + 7) // receipt-anchored, not now + 2 + 7
        XCTAssertNil(authRetry(error, now)) // never an auth wait
        XCTAssertTrue(OfflinePolicy.isUnreachable(error))
        let html = ApiError.http(status: 503, body: "<html>busy</html>", contentType: "text/html")
        XCTAssertNil(foregroundRetryFromError(html, now))
        XCTAssertTrue(friendlyWriteError(error, "fallback").hasPrefix("This is busy. Try again in"))
        XCTAssertTrue(readFailureMessage(error, "fallback").hasPrefix("This is busy. Try again in"))
    }

    func testARestoreGateRefusalIsAnchoredAtReceiptToo() {
        let response = HTTPURLResponse(url: URL(string: "https://example.test/")!, statusCode: 503, httpVersion: nil,
            headerFields: ["Content-Type": "application/json", "Retry-After": "4"])!
        let error = authHTTPError(response,
            Data(#"{"detail":{"code":"restore_gate_busy","message":"Busy."}}"#.utf8), nowEpochSeconds: now)
        let retry = foregroundRetryFromError(error, now + 3)!
        XCTAssertEqual(retry.code, "restore_gate_busy")
        XCTAssertEqual(retry.wait.deadlineEpochSeconds, now + 4) // receipt-anchored, not now + 3 + 4
    }

    func testZipBusyIsAForegroundBusyRefusal() {
        let retry = foregroundRetry(503, "zip_busy", "1", nil, now)!
        XCTAssertEqual(retry.kind, .busy)
        XCTAssertEqual(retry.wait.deadlineEpochSeconds, now + 1)
    }

    @MainActor
    func testAForegroundRefusalGatesOnlyItsOwnActionUntilTheReceiptDeadline() {
        // TWIN: Android ForegroundAdmissionTest ↔ web useAuthRetry (Person report link, hub
        // share, share-link form and schedule password replacement hold their wait here).
        let response = HTTPURLResponse(url: URL(string: "https://example.test/")!, statusCode: 503, httpVersion: nil,
            headerFields: ["Content-Type": "application/json", "Retry-After": "7"])!
        let busy = authHTTPError(response, Data(#"{"detail":{"code":"kdf_busy","message":"Busy."}}"#.utf8),
                                 nowEpochSeconds: now)
        let state = AuthRetryState()
        XCTAssertTrue(state.record(REPORT_LINK_ACTION, busy, now: now))
        XCTAssertFalse(state.canRetry(REPORT_LINK_ACTION, now + 6))
        XCTAssertEqual(state.message(REPORT_LINK_ACTION, now: now + 6), "This is busy. Try again in 1 second.")
        XCTAssertEqual(state.label(REPORT_LINK_ACTION, "Create link", now: now + 6), "Create link")
        XCTAssertTrue(state.canRetry(CREATE_LINK_ACTION, now + 6))
        // Expiry only re-enables an explicit retry; nothing is submitted.
        XCTAssertTrue(state.canRetry(REPORT_LINK_ACTION, now + 7))
        XCTAssertEqual(state.label(REPORT_LINK_ACTION, "Create link", now: now + 7), "Retry")
        let plain = ApiError.http(status: 400, body: #"{"detail":"bad"}"#, contentType: "application/json")
        XCTAssertFalse(state.record(CREATE_LINK_ACTION, plain, now: now))
        XCTAssertTrue(state.canRetry(CREATE_LINK_ACTION, now))
        XCTAssertEqual(schedulePasswordAction("s1"), "password:s1")
        XCTAssertTrue(isForegroundRefusal(busy))
    }

    func testTheAuthCopyIsUnchanged() {
        XCTAssertEqual(authWaitMessage(parseAuthRetry("120", nil, now), "x"), "Too many attempts. Try again in 2 minutes.")
        XCTAssertEqual(retryWaitText(parseAuthRetry("7", nil, now), "x"), "Try again in 7 seconds.")
        XCTAssertEqual(parseAuthRetry(nil, nil, now).retryAfterSeconds, 60)
        XCTAssertEqual(parseAuthRetry(nil, nil, now, fallbackSeconds: 1).retryAfterSeconds, 1)
    }

    // Twin vectors (web foregroundAdmission.test.ts ↔ Android ForegroundAdmissionTest.kt).
    func testTheKmsBusyRefusalKeepsItsReceiptDeadlineAndCopy() {
        let retry = foregroundRetry(503, "kms_busy", "120", nil, now)!
        XCTAssertEqual(retry.kind, .busy)
        XCTAssertEqual(foregroundWaitMessage(retry, "unused"), "This is busy. Try again in 2 minutes.")
        XCTAssertEqual(remainingForegroundRetry(retry, now + 2).wait.deadlineEpochSeconds, retry.wait.deadlineEpochSeconds)
        let seven = foregroundRetry(503, "kms_busy", "7", nil, now)!
        XCTAssertEqual(foregroundWaitMessage(seven, "unused"), "This is busy. Try again in 7 seconds.")
        XCTAssertEqual(foregroundWaitMessage(remainingForegroundRetry(seven, now + 2), "unused"),
                       "This is busy. Try again in 5 seconds.")
        let malformed = foregroundRetry(503, "kms_busy", "soon", nil, now)!
        XCTAssertEqual(foregroundWaitMessage(malformed, "unused"), "This is busy. Try again in 1 second.")
        XCTAssertNil(foregroundRetry(429, "kms_busy", "7", nil, now))
        XCTAssertNil(foregroundRetry(503, "kms_unknown", "7", nil, now))
        // Still a 503: unreachable for the offline policy, never a session rejection.
        let busy = ApiError.http(
            status: 503, body: #"{"detail":{"code":"kms_busy","message":"This is busy."}}"#,
            contentType: "application/json"
        )
        XCTAssertTrue(isForegroundRefusal(busy))
    }

    func testAPersistedBusyJobGetsSafeCopyWithoutATimer() {
        XCTAssertEqual(foregroundJobMessage("kms_busy"), "This is busy. Try again shortly.")
        XCTAssertNil(foregroundJobMessage("export_failed"))
        XCTAssertNil(foregroundJobMessage(nil))
    }

    // Twin vectors: web foregroundAdmission.test.ts ↔ Android ForegroundAdmissionTest.kt.
    func testAFailedJobsStoredErrorIsNeverRenderedRaw() {
        let vectors: [(String?, String)] = [
            ("kms_busy", "This is busy. Try again shortly."),
            ("policy_denied", "This action is no longer available for this family."),
            ("zip_busy", "This is busy. Try again shortly."),
            // An older server stored the sentence: it reads as the same busy copy.
            ("Build is busy. Try again shortly.", "This is busy. Try again shortly."),
            ("export_authorization_changed", "Prepare a new archive."),
            ("recovery_cancelled", "Cancelled during a service restore. Try again."),
            ("archive_invalid", "This archive couldn't be read. Export a new archive and try again."),
            ("archive_unsupported",
             "This isn't an archive this version of DossierMD can import. Check you chose a DossierMD archive."),
            ("archive_too_large", "This archive is too large to import here. Ask your operator to raise the limit."),
            ("archive_source_gone", "The uploaded archive is no longer available. Upload it again."),
            ("export_too_large", "This is too large to prepare in the background. Download it directly, or ask your operator to raise the limit."),
            ("backup_too_large", "This family has more data than one backup can hold. Ask your operator for help."),
            ("member_limit_reached",
             "This family has reached its person limit. Remove a person you no longer track, or ask your operator to raise the limit."),
            ("storage_limit_reached",
             "This family has reached its storage limit. Free up space or ask your operator to raise the limit."),
            ("person_creation_limit", "You have reached today's limit of 20 new people."),
            // Only the quota refusals an import can raise.
            ("user_limit_reached", "This couldn't be completed. Try again."),
            ("Cancelled by recovery.", "This couldn't be completed. Try again."),
            ("export_failed", "This couldn't be completed. Try again."),
            ("RuntimeError: Alex's archive member 3 is corrupt", "This couldn't be completed. Try again."),
            ("", "This couldn't be completed. Try again."),
            (nil, "This couldn't be completed. Try again."),
        ]
        for (stored, copy) in vectors {
            XCTAssertEqual(exportJobErrorMessage(stored), copy, String(describing: stored))
        }
    }

    // TWIN vectors: web useFormWrite.uploadRefusal.test.ts ↔ Android ForegroundAdmissionTest.kt.
    func testAnUploadRefusedByTheParserLaneIsDefinite() {
        func refusal(_ code: String, _ status: Int = 503, contentType: String = "application/json") -> Error {
            let response = HTTPURLResponse(url: URL(string: "https://example.test/")!, statusCode: status, httpVersion: nil,
                headerFields: ["Content-Type": contentType, "Retry-After": "5"])!
            return authHTTPError(response,
                Data(#"{"detail":{"code":"\#(code)","message":"Document processing is unavailable. Please try again."}}"#.utf8),
                nowEpochSeconds: now)
        }
        XCTAssertTrue(isDefiniteUploadRefusal(refusal("parser_unavailable")))
        XCTAssertTrue(isDefiniteUploadRefusal(refusal("parser_busy")))
        XCTAssertTrue(isDefiniteUploadRefusal(ApiError.http(status: 413, body: #"{"detail":"too big"}"#, contentType: "application/json")))
        XCTAssertFalse(isDefiniteUploadRefusal(refusal("kms_busy")))
        XCTAssertFalse(isDefiniteUploadRefusal(refusal("parser_unavailable", contentType: "text/html")))
        XCTAssertFalse(isDefiniteUploadRefusal(URLError(.networkConnectionLost)))
    }
}
