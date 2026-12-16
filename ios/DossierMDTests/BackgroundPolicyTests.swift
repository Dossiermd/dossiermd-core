import XCTest
@testable import DossierMD

/// Pins the "Data & background settings" policy: the Wi-Fi-only/metered gating for periodic sync
/// and for large transfers.
///
/// Twin of `android/app/src/test/java/com/dossiermd/BackgroundPolicyTest.kt` — shared-surface
/// numbers must match exactly. (The Kotlin twin also covers the background-level parse and the
/// per-job cadence table; both are Android-only and are not ported — see
/// `Data/BackgroundPolicy.swift`.)
final class BackgroundPolicyTests: XCTestCase {

    // --- allowBackgroundRun ---------------------------------------------------------------------

    func testAllowBackgroundRunTruthTable() {
        XCTAssertTrue(allowBackgroundRun(wifiOnly: false, isMetered: false))
        XCTAssertTrue(allowBackgroundRun(wifiOnly: false, isMetered: true))
        XCTAssertTrue(allowBackgroundRun(wifiOnly: true, isMetered: false))
        XCTAssertFalse(allowBackgroundRun(wifiOnly: true, isMetered: true))
    }

    // --- large-transfer confirmation ------------------------------------------------------------

    func testLargeTransferBytesIs5MiB() {
        XCTAssertEqual(LARGE_TRANSFER_BYTES, 5_242_880)
    }

    func testSizeBoundaryIsExact() {
        XCTAssertFalse(
            shouldConfirmLargeTransfer(sizeBytes: 5_242_879, wifiOnly: true, isMetered: true)
        )
        XCTAssertTrue(
            shouldConfirmLargeTransfer(sizeBytes: 5_242_880, wifiOnly: true, isMetered: true)
        )
    }

    func testAnUnknownSizeCountsAsLarge() {
        // Synchronous archive/backup downloads don't know their size ahead of time; spending an
        // unknown amount of someone's mobile data silently is worse than asking.
        XCTAssertTrue(shouldConfirmLargeTransfer(sizeBytes: nil, wifiOnly: true, isMetered: true))
        XCTAssertFalse(shouldConfirmLargeTransfer(sizeBytes: nil, wifiOnly: false, isMetered: true))
    }

    func testAHugeTransferIsUnconfirmedUnlessBothConditionsHold() {
        let huge: Int64 = 500 * 1024 * 1024
        XCTAssertFalse(shouldConfirmLargeTransfer(sizeBytes: huge, wifiOnly: false, isMetered: true))
        XCTAssertFalse(shouldConfirmLargeTransfer(sizeBytes: huge, wifiOnly: true, isMetered: false))
    }
}
