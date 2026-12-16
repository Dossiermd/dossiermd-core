import CryptoKit
import XCTest
@testable import DossierMD

/// The offline-resilience contract. Regression cover for the
/// "biometric unlock hangs / signs you out on a hospital network" bug: the app must treat
/// "can't reach the server" and "the server rejected you" as different things, and must never
/// wait on the network longer than the session deadline before falling back to the vault.
///
/// Twin of `android/app/src/test/java/com/dossiermd/OfflinePolicyTest.kt` — the rule and the
/// deadline numbers must match exactly.
final class OfflinePolicyTests: XCTestCase {

    func testRetryAgeUsesElapsedTimeAndParksUntrustedClocks() {
        // TWIN: OfflinePolicyTest.retryAgeUsesElapsedTimeAndParksUntrustedClocks.
        let now: Int64 = 1_792_152_000_000, day: Int64 = 86_400_000
        XCTAssertEqual(OfflinePolicy.FORM_RETRY_MAX_AGE_MS, 518_400_000)
        XCTAssertEqual(OfflinePolicy.QUEUE_RETRY_MAX_AGE_MS, 31_449_600_000)
        XCTAssertNil(OfflinePolicy.retryBlockReason(now, now, now + 364 * day - 1))
        XCTAssertEqual(OfflinePolicy.retryBlockReason(now, now, now + 364 * day), "expired")
        for capture: Int64? in [nil, 0, -1, Int64.max] {
            XCTAssertEqual(OfflinePolicy.retryBlockReason(capture, nil, now), "clock")
        }
        XCTAssertEqual(OfflinePolicy.retryBlockReason(now, now + 1000, now + 999), "clock")
        XCTAssertEqual(OfflinePolicy.retryBlockReason(now, now, now - 1), "clock")
        XCTAssertEqual(OfflinePolicy.retryBlockReason(now, now, now, -1), "clock")
        XCTAssertEqual(OfflinePolicy.retryBlockReason(now, now, now + 3_600_000, 364 * day), "expired")
        XCTAssertNil(OfflinePolicy.retryBlockReason(now, now, now + 6 * day - 1, maxAgeMs: OfflinePolicy.FORM_RETRY_MAX_AGE_MS))
        XCTAssertEqual(OfflinePolicy.retryBlockReason(now, now, now + 6 * day, maxAgeMs: OfflinePolicy.FORM_RETRY_MAX_AGE_MS), "expired")
        for instant in ["2026-03-29T00:30:00Z", "2026-10-25T01:30:00Z"] {
            let capture = Int64(ISO8601DateFormatter().date(from: instant)!.timeIntervalSince1970 * 1000)
            XCTAssertNil(OfflinePolicy.retryBlockReason(capture, capture, capture + 364 * day - 1))
            XCTAssertEqual(OfflinePolicy.retryBlockReason(capture, capture, capture + 364 * day), "expired")
        }
    }

    func testVaultFamilyMustStillBeInTheLiveMemberships() {
        // TWIN: android/app/src/test/java/com/dossiermd/OfflinePolicyTest.kt — same vectors.
        XCTAssertTrue(OfflinePolicy.vaultFamilyStillMember(nil, []))
        XCTAssertTrue(OfflinePolicy.vaultFamilyStillMember("a", ["a", "b"]))
        XCTAssertFalse(OfflinePolicy.vaultFamilyStillMember("a", ["b"]))
        XCTAssertFalse(OfflinePolicy.vaultFamilyStillMember("a", []))
    }

    private func http(_ status: Int) -> Error { ApiError.http(status: status, body: "", contentType: nil, requestId: nil, retryAfterSeconds: nil) }

    // --- Only the server can end a session ---

    func testUnauthorizedIsASessionRejection() {
        XCTAssertTrue(OfflinePolicy.isSessionRejected(http(401)))
    }

    func testForbiddenIsASessionRejection() {
        XCTAssertTrue(OfflinePolicy.isSessionRejected(http(403)))
    }

    func testNoNetworkIsNotASessionRejection() {
        XCTAssertFalse(OfflinePolicy.isSessionRejected(URLError(.notConnectedToInternet)))
        XCTAssertFalse(OfflinePolicy.isSessionRejected(URLError(.cannotFindHost)))
    }

    func testTimeoutIsNotASessionRejection() {
        // The hospital case: the network associates, the socket opens, nothing comes back.
        XCTAssertFalse(OfflinePolicy.isSessionRejected(URLError(.timedOut)))
        XCTAssertFalse(OfflinePolicy.isSessionRejected(URLError(.networkConnectionLost)))
    }

    func testCaptivePortalHtmlIsNotASessionRejection() {
        // Wi-Fi splash pages answer 200 with HTML; JSONDecoder then throws. Treating that as
        // "your session expired" is what used to sign the user out and wipe their vault.
        let decodeFailure = DecodingError.dataCorrupted(
            .init(codingPath: [], debugDescription: "<html>")
        )
        XCTAssertFalse(OfflinePolicy.isSessionRejected(decodeFailure))
    }

    func testServerOutageIsNotASessionRejection() {
        for status in [500, 502, 503, 504, 511] {
            XCTAssertFalse(
                OfflinePolicy.isSessionRejected(http(status)),
                "HTTP \(status) must not end the session"
            )
        }
    }

    func testOtherClientErrorsAreNotSessionRejections() {
        // 404/409/422 are about the request, not the session.
        for status in [400, 404, 409, 422, 429] {
            XCTAssertFalse(
                OfflinePolicy.isSessionRejected(http(status)),
                "HTTP \(status) must not end the session"
            )
        }
    }

    func testNilIsNotASessionRejection() {
        XCTAssertFalse(OfflinePolicy.isSessionRejected(nil))
    }

    // --- "We could not reach DossierMD" (the vault/queue gate) ---

    private func http(_ status: Int, _ contentType: String?, _ body: String) -> Error {
        ApiError.http(status: status, body: body, contentType: contentType, requestId: nil, retryAfterSeconds: nil)
    }

    func testRetiredLinkDoesNotRejectTheSession() {
        // TWIN: OfflinePolicyTest.`a retired link does not reject the session`. A 410
        // legacy_link_retired is about the old link, never the signed-in session.
        let retired = http(410, "application/json",
            "{\"detail\":{\"code\":\"legacy_link_retired\",\"message\":\"\(LEGACY_LINK_RETIRED)\"}}")
        XCTAssertFalse(OfflinePolicy.isSessionRejected(retired))
        XCTAssertFalse(OfflinePolicy.isApiRejection(retired))
        XCTAssertFalse(OfflinePolicy.isUnreachable(retired))
        XCTAssertEqual(LEGACY_LINK_RETIRED, "This link format has expired. Ask for a new link.")
    }

    func testAProxy503IsUnreachableButA422IsNot() {
        // The vault read and the write capture were gated on URLError alone, so a proxy's
        // 502/503 while the server restarts skipped both.
        for status in [500, 502, 503, 504] {
            XCTAssertTrue(
                OfflinePolicy.isUnreachable(http(status, "text/html", "<html>down</html>")),
                "HTTP \(status)"
            )
        }
        // Validation and conflict answers are DossierMD speaking; queueing them only fails later.
        for status in [400, 404, 409, 422, 429] {
            XCTAssertFalse(
                OfflinePolicy.isUnreachable(http(status, "application/json", #"{"detail":"x"}"#)),
                "HTTP \(status)"
            )
        }
    }

    func testACaptivePortalsHtml403IsUnreachable() {
        XCTAssertTrue(OfflinePolicy.isUnreachable(http(403, "text/html", "<html>Sign in to Wi-Fi</html>")))
        XCTAssertTrue(OfflinePolicy.isUnreachable(http(401, "text/html; charset=utf-8", "<html>Authelia</html>")))
        // No Content-Type at all is not our API either.
        XCTAssertTrue(OfflinePolicy.isUnreachable(http(403, nil, "")))
    }

    func testAnApiJson403IsNotUnreachable() {
        XCTAssertFalse(OfflinePolicy.isUnreachable(http(403, "application/json", #"{"detail":"Forbidden"}"#)))
        XCTAssertFalse(OfflinePolicy.isUnreachable(http(401, "application/json", #"{"detail":"x"}"#)))
    }

    func testACancelledRequestIsNotUnreachable() {
        // URLSession reports a cancelled task as URLError(.cancelled). Leaving a screen mid-read
        // must not serve the vault and mark the whole app offline, and a write cancelled
        // mid-flight must not be queued under a fresh key and sent twice.
        XCTAssertFalse(OfflinePolicy.isTransportFailure(URLError(.cancelled)))
        XCTAssertFalse(OfflinePolicy.isUnreachable(URLError(.cancelled)))
        XCTAssertFalse(OfflinePolicy.isUnreachable(CancellationError()))
    }

    func testATransportFailureIsUnreachableAndOrdinaryLocalWorkIsNot() {
        XCTAssertTrue(OfflinePolicy.isTransportFailure(KnownOfflineError()))
        XCTAssertTrue(OfflinePolicy.isUnreachable(KnownOfflineError()))
        XCTAssertFalse(OfflinePolicy.isApiRejection(KnownOfflineError()))
        XCTAssertFalse(OfflinePolicy.isSessionRejected(KnownOfflineError()))
        for code: URLError.Code in [.timedOut, .notConnectedToInternet, .cannotFindHost, .networkConnectionLost] {
            XCTAssertTrue(OfflinePolicy.isTransportFailure(URLError(code)), "\(code)")
            XCTAssertTrue(OfflinePolicy.isUnreachable(URLError(code)), "\(code)")
        }
        XCTAssertFalse(OfflinePolicy.isUnreachable(CocoaError(.fileReadNoSuchFile)))
        // A 2xx body our DTOs can't read is schema drift, not an outage (OfflineFallbackApi).
        XCTAssertFalse(OfflinePolicy.isUnreachable(
            DecodingError.dataCorrupted(.init(codingPath: [], debugDescription: "<html>"))
        ))
        XCTAssertFalse(OfflinePolicy.isUnreachable(nil))
    }

    // --- Only DossierMD itself may destroy the session ---

    func testAnHtml403IsNotAnApiRejection() {
        // A hotel or hospital portal answers 403 with its own sign-in page. Treating that as the
        // server ending the session wiped the vault and the unsynced queue.
        XCTAssertFalse(OfflinePolicy.isApiRejection(http(403, "text/html", "<html>Sign in</html>")))
        XCTAssertFalse(OfflinePolicy.isApiRejection(http(401, "text/html; charset=utf-8", "<html>")))
        // The render-only rule is unchanged: it still reads any 401/403 as a rejection.
        XCTAssertTrue(OfflinePolicy.isSessionRejected(http(403, "text/html", "<html>Sign in</html>")))
    }

    func testAJson401IsAnApiRejection() {
        XCTAssertTrue(OfflinePolicy.isApiRejection(http(401, "application/json", #"{"detail":"x"}"#)))
        XCTAssertTrue(OfflinePolicy.isApiRejection(http(403, "Application/JSON; charset=utf-8", "{}")))
        XCTAssertFalse(OfflinePolicy.isApiRejection(http(422, "application/json", "{}")))
        XCTAssertFalse(OfflinePolicy.isApiRejection(http(500, "application/json", "{}")))
        XCTAssertFalse(OfflinePolicy.isApiRejection(URLError(.timedOut)))
        XCTAssertFalse(OfflinePolicy.isApiRejection(nil))
    }

    func testExplicitClientRefusalsStillRequireTheApisJsonResponse() {
        let refusalCodes = Set(400...499)
        XCTAssertTrue(OfflinePolicy.isApiRejection(http(422, "application/json", "{}"), statusCodes: refusalCodes))
        XCTAssertFalse(OfflinePolicy.isApiRejection(http(403, "text/html", "<html>"), statusCodes: refusalCodes))
        XCTAssertFalse(OfflinePolicy.isApiRejection(http(422, "application/json", "{}")))
    }

    func testAMissingContentTypeIsNotAnApiRejection() {
        XCTAssertFalse(OfflinePolicy.isApiRejection(http(401, nil, "")))
        XCTAssertFalse(OfflinePolicy.isApiRejection(http(401)))
    }

    func testAuthenticatorClearRunsRepositoryCleanupAndNotifiesTheActiveSessionOwner() {
        let cleanup = DispatchSemaphore(value: 0)
        let notification = DispatchSemaphore(value: 0)
        let tokens = TokenStore()
        tokens.setSessionRejectionCleanup { _ in cleanup.signal() }
        tokens.setSessionRejectionHandler { _ in notification.signal() }

        tokens.clearBlocking()

        XCTAssertEqual(cleanup.wait(timeout: .now() + 1), .success)
        XCTAssertEqual(notification.wait(timeout: .now() + 1), .success)
    }

    func testAuthenticatorClearWipesVaultWithoutAViewModelOwner() {
        let directory = FileManager.default.temporaryDirectory
            .appendingPathComponent(UUID().uuidString, isDirectory: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        let key = SymmetricKey(size: .bits256)
        let vault = OfflineVault(baseDir: directory, key: { key })
        vault.setActiveScope("user-1", "family-1")
        vault.write("user-1", "family-1", VaultDatasets.ME, "{}")
        let tokens = TokenStore()
        let api = ApiService(tokens: tokens)
        let repository = DossierMDRepository(api: api, tokens: tokens, vault: vault)

        tokens.clearBlocking()

        XCTAssertNil(vault.activeScope())
        withExtendedLifetime(repository) {}
    }

    // --- The deadlines that stop the hang ---

    func testDeadlinesMatchTheAndroidTwin() {
        // Pinned so the twins can't drift and so nobody quietly raises them back into a hang.
        XCTAssertEqual(OfflinePolicy.sessionDeadline, 4)
        XCTAssertEqual(OfflinePolicy.readDeadline, 20)
        XCTAssertEqual(OfflinePolicy.recoveryDeadline, 20)
        XCTAssertEqual(OfflinePolicy.recoveryRetryInitial, 2)
        XCTAssertEqual(OfflinePolicy.recoveryRetryMax, 30)
        XCTAssertEqual(OfflinePolicy.vaultAttemptDeadline, 12)
        XCTAssertEqual(OfflinePolicy.writeDeadline, 6)
        XCTAssertEqual(OfflinePolicy.formWriteDeadline, 20)
        XCTAssertEqual(OfflinePolicy.longRequestDeadline, 300)
        XCTAssertLessThan(OfflinePolicy.sessionDeadline, OfflinePolicy.readDeadline)
    }

    func testTheVaultAttemptIsStrictlyShorterThanTheScreenDeadline() {
        // A tie goes to the screen's timer, which cancels the fallback mid-attempt — so the vault
        // snapshot was never read on exactly the network it exists for (Android
        // OfflineFallbackDeadlineTest). The ordering is the contract, not the numbers.
        XCTAssertLessThan(OfflinePolicy.vaultAttemptDeadline, OfflinePolicy.readDeadline)
        // A form that saves through the quick-log path must let the capture win the race.
        XCTAssertLessThan(OfflinePolicy.writeDeadline, OfflinePolicy.formWriteDeadline)
        XCTAssertLessThanOrEqual(OfflinePolicy.formWriteDeadline, OfflinePolicy.readDeadline)
        // Below the 10 s URLSession inactivity timeout (Network.swift), so an offline capture
        // never pays it.
        XCTAssertLessThan(OfflinePolicy.writeDeadline, 10)
    }

    func testARequestThatNeverAnswersGivesUpAtTheDeadline() async throws {
        // The bug, in miniature: a server that accepts the connection and never replies. The
        // caller must come back at the deadline instead of blocking on the request timeout.
        let started = Date()
        let result: String? = try await OfflinePolicy.withDeadline(0.2) {
            try await Task.sleep(nanoseconds: 60 * 1_000_000_000)
            return "live"
        }
        XCTAssertNil(result)
        XCTAssertLessThan(Date().timeIntervalSince(started), 5)
    }

    func testDeadlineReturnsEvenWhenTheWorkIgnoresCancellation() async throws {
        // A task group waits for every child before it returns, so work that never checks for
        // cancellation (a waiter parked on another task's result) held a 4-second restore until
        // that work itself ended — the deadline was only as good as the work's manners.
        let started = Date()
        let result: String? = try await OfflinePolicy.withDeadline(0.2) {
            // Detached, so cancelling the worker never reaches this sleep.
            _ = await Task.detached { try? await Task.sleep(nanoseconds: 3 * 1_000_000_000) }.value
            return "late"
        }
        XCTAssertNil(result)
        XCTAssertLessThan(Date().timeIntervalSince(started), 1)
    }

    func testTheWorkIsCancelledWhenTheDeadlineWins() async throws {
        // An abandoned request must not keep running after the caller has moved on.
        let cancelled = expectation(description: "the work saw its cancellation")
        let _: String? = try await OfflinePolicy.withDeadline(0.2) {
            do { try await Task.sleep(nanoseconds: 60 * 1_000_000_000) } catch { cancelled.fulfill() }
            return "late"
        }
        await fulfillment(of: [cancelled], timeout: 2)
    }

    func testACancelledCallerIsReleasedWithCancellationErrorEvenWhenTheWorkIgnoresIt() async {
        // Leaving a screen cancels its read. The caller must come back at once with a
        // CancellationError — not sit out the deadline, and not get a nil that reads as "timed out".
        let caller = Task { () -> (Error?, TimeInterval) in
            let started = Date()
            do {
                let _: String? = try await OfflinePolicy.withDeadline(10) {
                    _ = await Task.detached { try? await Task.sleep(nanoseconds: 3 * 1_000_000_000) }.value
                    return "late"
                }
                return (nil, Date().timeIntervalSince(started))
            } catch {
                return (error, Date().timeIntervalSince(started))
            }
        }
        try? await Task.sleep(nanoseconds: 100_000_000)
        caller.cancel()
        let (error, elapsed) = await caller.value
        XCTAssertTrue(error is CancellationError, "got \(String(describing: error))")
        XCTAssertLessThan(elapsed, 1)
    }

    func testAHealthyRequestIsUnaffectedByTheDeadline() async throws {
        let result: String? = try await OfflinePolicy.withDeadline(OfflinePolicy.sessionDeadline) {
            "live"
        }
        XCTAssertEqual(result, "live")
    }

    func testAThrownErrorPropagatesRatherThanLookingLikeATimeout() async {
        // A 401 must reach the caller as a 401 — collapsing it into "nil, timed out" would make
        // a genuinely revoked session look like an offline one and never sign the user out.
        do {
            let _: String? = try await OfflinePolicy.withDeadline(OfflinePolicy.sessionDeadline) {
                throw ApiError.http(status: 401, body: "", contentType: nil, requestId: nil, retryAfterSeconds: nil)
            }
            XCTFail("expected the error to propagate")
        } catch {
            XCTAssertTrue(OfflinePolicy.isSessionRejected(error))
        }
    }

    /// Android twin: `aSecurityHoldIsAnAnswerAboutTheChangeNotTheSession`.
    func testASecurityHoldIsAnAnswerAboutTheChangeNotTheSession() {
        let hold = http(403, "application/json",
            #"{"detail":{"code":"security_hold","message":"Later.","retry_after_seconds":60}}"#)
        XCTAssertTrue(OfflinePolicy.isSecurityHold(hold))
        XCTAssertFalse(OfflinePolicy.isSessionRejected(hold))
        XCTAssertTrue(OfflinePolicy.isApiRejection(hold))
        XCTAssertFalse(OfflinePolicy.isUnreachable(hold))
        // Only DossierMD's own 403 with exactly that code.
        let forbidden = http(403, "application/json", #"{"detail":"not allowed"}"#)
        XCTAssertFalse(OfflinePolicy.isSecurityHold(forbidden))
        XCTAssertTrue(OfflinePolicy.isSessionRejected(forbidden))
        let portal = http(403, "text/html", #"{"detail":{"code":"security_hold"}}"#)
        XCTAssertFalse(OfflinePolicy.isSecurityHold(portal))
        XCTAssertTrue(OfflinePolicy.isSessionRejected(portal))
        let refused = http(401, "application/json", #"{"detail":{"code":"security_hold"}}"#)
        XCTAssertFalse(OfflinePolicy.isSecurityHold(refused))
        XCTAssertTrue(OfflinePolicy.isSessionRejected(refused))
    }
}

// Shared fixed clock for real queue/repository/drain fixtures; no device-time assertions.
final class MutableRetryClock {
    var wall: Int64 = 1_792_152_000_000
    var mono: Int64 = 1000
    var clock: RetryClock { RetryClock(wallMs: { self.wall }, monotonicMs: { self.mono }) }
}
