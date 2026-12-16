import XCTest
@testable import DossierMD

/// Pure decisions behind the iOS malware-scan UI. Port of Android `FileScanGateTest.kt`
/// (same vectors), plus the polling cadence Android pins in `DocumentScanStateTest`.
final class FileScanGateTests: XCTestCase {
    override func setUp() { PendingUploads.shared.clear() }
    override func tearDown() { PendingUploads.shared.clear() }

    private func doc(_ id: String = "d1", name: String = "scan.pdf", status: String? = "pending") -> DocumentOut {
        DocumentOut(id: id, member_id: "m1", filename: name, content_type: "application/pdf",
                    document_type: "letter", scan_status: status)
    }

    private func http(_ code: Int, _ detail: String) -> ApiError {
        .http(status: code, body: #"{"detail":"\#(detail)"}"#, contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
    }

    func testGateServablePendingLocalAndRemoved() {
        XCTAssertEqual(scanGate("clean", false), .OPEN)
        XCTAssertEqual(scanGate("not_scanned", false), .OPEN)
        XCTAssertEqual(scanGate(nil, false), .REMOVED) // no verdict is not approval
        XCTAssertEqual(scanGate("pending", false), .CHECKING)
        XCTAssertEqual(scanGate("pending", true), .LOCAL)
        XCTAssertEqual(scanGate("blocked", false), .REMOVED)
        XCTAssertEqual(scanGate("blocked", true), .REMOVED) // a local copy never un-blocks
        XCTAssertEqual(scanGate("some_future_state", false), .REMOVED)
    }

    func testGateHintStatesTheReason() {
        XCTAssertEqual(scanGateHint(.CHECKING), SCAN_PENDING_HINT)
        XCTAssertEqual(scanGateHint(.REMOVED), SCAN_BLOCKED_HINT)
        XCTAssertNil(scanGateHint(.OPEN))
        XCTAssertNil(scanGateHint(.LOCAL))
    }

    func testGateForADocumentReadsTheLocalCacheOnlyWhilePending() {
        XCTAssertEqual(scanGateFor(doc()), .CHECKING)
        PendingUploads.shared.put("d1", bytes: Data([1]), contentType: "application/pdf")
        XCTAssertEqual(scanGateFor(doc()), .LOCAL)
        // The same id once the server reports clean: servable, the cache is irrelevant.
        XCTAssertEqual(scanGateFor(doc(status: "clean")), .OPEN)
        XCTAssertEqual(scanGateFor(doc(status: "blocked")), .REMOVED)
    }

    func testLocalCopyOnlyForASingleUnprotectedNonZipWithTheSameName() {
        let one = [doc(name: "scan.pdf")]
        XCTAssertTrue(keepsLocalCopy("scan.pdf", one, passwordSent: false))
        XCTAssertFalse(keepsLocalCopy("scan.pdf", one, passwordSent: true), "password: stored bytes are the decrypted ones")
        XCTAssertFalse(keepsLocalCopy("bundle.zip", [doc(name: "bundle.zip")], passwordSent: false), "zip expands to several files")
        XCTAssertFalse(keepsLocalCopy("BUNDLE.ZIP", [doc(name: "BUNDLE.ZIP")], passwordSent: false), "BUNDLE.ZIP")
        XCTAssertFalse(keepsLocalCopy("IMG_1.jpg", one, passwordSent: false), "server renamed it")
        XCTAssertFalse(keepsLocalCopy("scan.pdf", one + [doc("d2", name: "scan.pdf")], passwordSent: false), "two stored files")
        XCTAssertFalse(keepsLocalCopy("scan.pdf", [], passwordSent: false), "nothing stored")
        XCTAssertFalse(keepsLocalCopy("scan.pdf", [doc(status: "clean")], passwordSent: false), "already settled: nothing to bridge")
        // A zip content type under another name: the same vector as web and Android.
        XCTAssertFalse(keepsLocalCopy("bundle", [doc(name: "bundle")], passwordSent: false, contentType: "application/zip"), "zip type")
        XCTAssertTrue(keepsLocalCopy("scan.pdf", one, passwordSent: false, contentType: "application/pdf"), "pdf type")
    }

    func testReplacingAPhotoBumpsTheRefetchKeyUnlessTheAnswerIsPending() {
        // Pending: a bump would re-create on the OLD clean status, evict the local copy and 409 on /photo.
        XCTAssertFalse(bumpsPhotoVersion("pending"))
        XCTAssertTrue(bumpsPhotoVersion("clean"))
        XCTAssertTrue(bumpsPhotoVersion("not_scanned"))
        XCTAssertTrue(bumpsPhotoVersion(nil)) // an older server sends none
        // A second replacement while the first is still pending: safe (and needed) to re-key.
        XCTAssertTrue(bumpsPhotoVersion("pending", "pending"))
        XCTAssertFalse(bumpsPhotoVersion("pending", "clean"))
    }

    func testACollectionIsCheckingWhileAnySliceIsPending() {
        XCTAssertEqual(collectionScanStatus([doc("a", status: "clean"), doc("b", status: "pending")]), "pending")
        XCTAssertEqual(collectionScanStatus([doc("a", status: "clean"), doc("b", status: nil)]), "clean")
        XCTAssertNil(collectionScanStatus([]))
        // Missing originals (same vectors as web fileScan.test.ts / Android FileScanGateTest.kt).
        var missingClean = doc("m", status: "clean"); missingClean.file_available = false
        var missingPending = doc("p", status: "pending"); missingPending.file_available = false
        XCTAssertEqual(collectionScanStatus([missingClean]), "blocked")
        XCTAssertEqual(collectionScanStatus([missingPending]), "blocked")
        XCTAssertEqual(collectionScanStatus([missingPending, doc("c", status: "clean")]), "clean")
        XCTAssertEqual(collectionScanStatus([missingClean, doc("q", status: "pending")]), "pending")
    }

    // TWIN: Android FileScanGateTest.a_missing_original_is_removed_with_its_own_hint_and_neutral_tone.
    func testAMissingOriginalIsRemovedWithItsOwnHintAndNeutralTone() {
        var missing = doc("m", status: "clean"); missing.file_available = false
        var missingPending = doc("p", status: "pending"); missingPending.file_available = false
        XCTAssertEqual(scanGateFor(missing), .REMOVED)
        XCTAssertEqual(scanGateFor(missingPending), .REMOVED)
        XCTAssertEqual(scanGateHint(.REMOVED, fileAvailable: false), FILE_UNAVAILABLE_ERROR)
        XCTAssertEqual(scanGateHint(.REMOVED), SCAN_BLOCKED_HINT)
        XCTAssertEqual(scanTagTone(FILE_UNAVAILABLE_LABEL), .MUTED)
        XCTAssertEqual(scanTagTone(SCAN_BLOCKED_LABEL), .CLAY)
        XCTAssertEqual(scanTagTone(SCAN_PENDING_LABEL), .OCHRE)
    }

    func testSettledRowsEvictTheirLocalCopyAndPendingRowsKeepIt() {
        PendingUploads.shared.put("a", bytes: Data([1]), contentType: "application/pdf")
        PendingUploads.shared.put("b", bytes: Data([2]), contentType: "application/pdf")
        evictScanned([doc("a", status: "clean"), doc("b", status: "pending")])
        XCTAssertNil(PendingUploads.shared.get("a"))
        XCTAssertNotNil(PendingUploads.shared.get("b"))
        evictScanned([doc("b", status: "blocked")])
        XCTAssertNil(PendingUploads.shared.get("b"))
    }

    func testFriendlyWriteErrorMapsOnlyTheExactScanCodes() {
        XCTAssertEqual(friendlyWriteError(http(409, "file_scan_pending"), "x"), SCAN_PENDING_ERROR)
        XCTAssertEqual(friendlyWriteError(http(410, "file_blocked"), "x"), SCAN_BLOCKED_ERROR)
        // Another 409 / 410 detail is not remapped, and the right code on the wrong status is not either.
        XCTAssertEqual(friendlyWriteError(http(409, "some other conflict"), "x"), "some other conflict")
        XCTAssertEqual(friendlyWriteError(http(410, "file_scan_pending"), "x"), "file_scan_pending")
        XCTAssertEqual(friendlyWriteError(http(409, "file_blocked"), "x"), "file_blocked")
    }

    func testScanFailureMessageShowsMappedCopyElseTheCallersFallback() {
        XCTAssertEqual(scanFailureMessage(http(409, "file_scan_pending"), "Couldn't download"), SCAN_PENDING_ERROR)
        XCTAssertEqual(scanFailureMessage(http(410, "file_blocked"), "Couldn't download"), SCAN_BLOCKED_ERROR)
        XCTAssertEqual(scanFailureMessage(http(409, "other"), "Couldn't download"), "Couldn't download")
        XCTAssertEqual(scanFailureMessage(http(500, "file_blocked"), "Couldn't download"), "Couldn't download")
        XCTAssertEqual(scanFailureMessage(URLError(.notConnectedToInternet), "Couldn't download"), "Couldn't download")
    }

    func testReadFailureMessageOrdersOfflineThenScanThenFallback() {
        let fb = "Could not read this document."
        // Unreachable wins, even over a would-be scan code on a 5xx.
        XCTAssertEqual(readFailureMessage(URLError(.notConnectedToInternet), fb), LoadState<Void>.timedOutMessage)
        XCTAssertEqual(readFailureMessage(http(503, "file_blocked"), fb), LoadState<Void>.timedOutMessage)
        XCTAssertEqual(readFailureMessage(http(409, "file_scan_pending"), fb), SCAN_PENDING_ERROR)
        XCTAssertEqual(readFailureMessage(http(410, "file_blocked"), fb), SCAN_BLOCKED_ERROR)
        XCTAssertEqual(readFailureMessage(http(422, "bad"), fb), fb)
    }

    func testMealPhotoEstimateKeepsMalwareAndScanCopy() {
        XCTAssertEqual(estimateErrorMessage(http(409, "file_scan_pending")), SCAN_PENDING_ERROR)
        XCTAssertEqual(estimateErrorMessage(http(410, "file_blocked")), SCAN_BLOCKED_ERROR)
        // The scanner being down is a 503: it must not read as "photo estimation isn't available".
        XCTAssertEqual(
            estimateErrorMessage(http(503, "malware_scanner_unavailable")),
            "Couldn't scan the file for malware — please try again shortly."
        )
        // A malware rejection must not read as an unreadable photo.
        XCTAssertEqual(
            estimateErrorMessage(http(422, "malware_detected")),
            "That photo failed a malware scan and wasn't saved."
        )
        XCTAssertEqual(
            estimateErrorMessage(http(503, "unavailable")),
            "Photo estimation isn't available here. Describe your meal instead."
        )
    }

    func testABlockedNotificationOpensItsDocumentAndAPhotoStaysOnTheList() {
        XCTAssertEqual(
            notificationActionRoute(NotificationOut(id: "n", kind: "file_blocked", document_id: "doc-9")),
            "document/doc-9"
        )
        XCTAssertNil(notificationActionRoute(NotificationOut(id: "n", kind: "file_blocked", document_id: nil)))
        XCTAssertNil(notificationActionRoute(NotificationOut(id: "n", kind: "file_blocked", document_id: " ")))
        XCTAssertEqual(FILE_BLOCKED_NOTIFICATION, "A file didn't pass the security check and was removed. It was never shared.")
        // The OS-notification allowlist takes the document route, anchored and id-shaped only.
        XCTAssertTrue(isAllowedPendingRoute("document/doc-9"))
        XCTAssertFalse(isAllowedPendingRoute("document"))
        XCTAssertFalse(isAllowedPendingRoute("document/"))
        XCTAssertFalse(isAllowedPendingRoute("document/doc-9/content"))
        XCTAssertTrue(isAllowedPendingRoute("document/doc-9?share=true"))
        XCTAssertEqual(pendingNavDestination("document/doc-9?share=true"), "document/doc-9")
        XCTAssertFalse(isAllowedPendingRoute("document/..%2Fsettings"))
        XCTAssertFalse(isAllowedPendingRoute("document//doc-9"))
    }

    func testABlockedNotificationIsDeliveredAsFileRemovedNeverAsAReminder() {
        // The OS delivery copy (lock screen): it used to fall through to "Reminder" / "Alex · date".
        let n = NotificationOut(id: "n", kind: "file_blocked", member_name: "Alex", due_on: "2026-10-10")
        XCTAssertEqual(Reminders.title(for: n), FILE_BLOCKED_TITLE)
        XCTAssertEqual(Reminders.body(for: n), FILE_BLOCKED_NOTIFICATION)
    }

    func testScanPollingFollowsTheCadenceAndStops() {
        // 24 waits of 5 s (to 2 min), then 16 of 30 s (to 10 min), then none: 40 re-loads.
        var clock = ScanPollClock()
        var waits: [Int64] = []
        while let wait = clock.next() { waits.append(wait) }
        XCTAssertEqual(waits.count, 40)
        XCTAssertEqual(waits.filter { $0 == 5_000 }.count, 24)
        XCTAssertEqual(waits.filter { $0 == 30_000 }.count, 16)
        XCTAssertEqual(clock.elapsedMs, 600_000)
        XCTAssertNil(clock.next())
        // A new pending stretch starts a new clock (the task restarts on its key): 5 s again.
        var restarted = ScanPollClock()
        XCTAssertEqual(restarted.next(), 5_000)
    }
}
