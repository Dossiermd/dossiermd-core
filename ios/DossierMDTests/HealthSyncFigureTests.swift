import XCTest
@testable import DossierMD

/// The health-sync receipt names the sleep sessions that did not upload.
/// Sleep goes up one night at a time; a receipt that counted the readings alone reported an import
/// that lost nights as complete. Twin of Android `healthSyncFigure` / `healthSyncHasFigure`
/// (`ui/HealthSyncPresentation.kt`), for the fields the iOS sync reports.
final class HealthSyncFigureTests: XCTestCase {
    func testTheFigureCountsTheReadingsTheServerTook() {
        XCTAssertEqual(healthSyncFigure(HealthSyncResult(count: 1, incremental: true)), "1 reading")
        XCTAssertEqual(healthSyncFigure(HealthSyncResult(count: 42, incremental: true)), "42 readings")
    }

    func testTheFigureNamesTheSleepSessionsThatDidNotUpload() {
        XCTAssertEqual(
            healthSyncFigure(HealthSyncResult(count: 42, incremental: true, sleepImported: 3, sleepFailed: 1)),
            "42 readings and 3 sleep sessions (1 sleep session did not upload)"
        )
        XCTAssertEqual(
            healthSyncFigure(HealthSyncResult(count: 0, incremental: true, sleepFailed: 30)),
            "0 readings (30 sleep sessions did not upload)"
        )
    }

    /// A night is stored only as a sleep entry, so the receipt names it. Twin vectors: Android
    /// `HealthSyncHeroTest.newNightsAreNamedBesideTheReadingsOrAlone`.
    func testTheFigureNamesNewNights() {
        XCTAssertEqual(
            healthSyncFigure(HealthSyncResult(count: 42, incremental: true, sleepImported: 3)),
            "42 readings and 3 sleep sessions"
        )
        XCTAssertEqual(healthSyncFigure(HealthSyncResult(count: 0, incremental: true, sleepImported: 1)), "1 sleep session")
        XCTAssertTrue(healthSyncHasFigure(HealthSyncResult(count: 0, incremental: true, sleepImported: 1)))
    }

    /// A sync that stored nothing but lost a night has something to say — it is not "Up to date".
    func testALostNightIsAFigureEvenWithNoReadings() {
        XCTAssertFalse(healthSyncHasFigure(HealthSyncResult(count: 0, incremental: true)))
        XCTAssertTrue(healthSyncHasFigure(HealthSyncResult(count: 0, incremental: true, sleepFailed: 1)))
        XCTAssertTrue(healthSyncHasFigure(HealthSyncResult(count: 3, incremental: false)))
    }

    /// Twin vectors: Android `HealthSyncHeroTest.storedAndHeldReadingsAreNamedNotCountedAsMissing`.
    func testStoredAndHeldReadingsAreNamed() {
        XCTAssertEqual(
            healthSyncFigure(HealthSyncResult(count: 42, incremental: true, skippedStored: 1398)),
            "42 readings (1398 already in your record, left as they are)"
        )
        XCTAssertEqual(
            healthSyncFigure(HealthSyncResult(count: 42, incremental: true, heldForKeys: 6)),
            "42 readings (6 waiting until your encryption keys are unlocked)"
        )
        XCTAssertEqual(
            healthSyncFigure(HealthSyncResult(count: 0, incremental: true, skippedCloud: 3, skippedStored: 2, heldForKeys: 1)),
            "0 readings (3 skipped — a cloud connection supplies them; 2 already in your record, left as they are; " +
            "1 waiting until your encryption keys are unlocked)"
        )
        // Every sync reads a few days again, so readings already in the record are no figure alone.
        XCTAssertFalse(healthSyncHasFigure(HealthSyncResult(count: 0, incremental: true, skippedStored: 5)))
        XCTAssertTrue(healthSyncHasFigure(HealthSyncResult(count: 0, incremental: true, heldForKeys: 1)))
        // Nor "Up to date": the value on the phone may have changed.
        XCTAssertEqual(healthSyncNothingNew(HealthSyncResult(count: 0, incremental: false, skippedStored: 5)),
                       "No new readings. 5 were already in your record and were left as they are.")
        XCTAssertEqual(healthSyncNothingNew(HealthSyncResult(count: 0, incremental: true, skippedStored: 1)),
                       "No new readings. 1 was already in your record and was left as it is.")
        XCTAssertEqual(healthSyncNothingNew(HealthSyncResult(count: 0, incremental: true)),
                       "Up to date — no new readings since your last sync.")
        XCTAssertNil(healthSyncNothingNew(HealthSyncResult(count: 0, incremental: false)))
    }

    /// Twin vectors: Android `HealthSyncHeroTest`.
    func testRefusedItemsAndOlderDataAreNamed() {
        XCTAssertEqual(healthRefusedNote(HealthSyncResult(count: 1, incremental: true)), "")
        XCTAssertEqual(healthMoreNote(HealthSyncResult(count: 1, incremental: true)), "")
        let items = (1...4).map { RefusedHealthItem(what: "Weight", day: "2026-09-0\($0)", reason: "must be between 0.2 and 500.") }
        let result = HealthSyncResult(count: 1, incremental: true, refused: items, moreToSend: true)
        let named = (1...3).map { "Weight on \(fmtDate("2026-09-0\($0)")): must be between 0.2 and 500" }
        XCTAssertEqual(healthRefusedNote(result), " Not accepted: \(named.joined(separator: "; ")); and 1 more.")
        XCTAssertEqual(healthMoreNote(result), " Older data is still to come with the next sync.")
        XCTAssertTrue(healthSyncHasFigure(HealthSyncResult(count: 0, incremental: false, refused: items)),
                      "a refused reading is not \"no data\"")
        XCTAssertTrue(healthReimportMessage(result).hasSuffix(healthRefusedNote(result)))
    }

    func testCloudSkipsAreNamedNotCountedAsMissing() {
        XCTAssertEqual(
            healthSyncFigure(HealthSyncResult(count: 42, incremental: true, skippedCloud: 258)),
            "42 readings (258 skipped — a cloud connection supplies them)"
        )
        XCTAssertEqual(
            healthSyncFigure(HealthSyncResult(count: 0, incremental: true, sleepFailed: 1, skippedCloud: 3)),
            "0 readings (1 sleep session did not upload; 3 skipped — a cloud connection supplies them)"
        )
        XCTAssertTrue(healthSyncHasFigure(HealthSyncResult(count: 0, incremental: true, skippedCloud: 5)))
        XCTAssertFalse(healthSyncHasFigure(HealthSyncResult(count: 0, incremental: true)))
    }

    // MARK: - re-import. Twin: Android HealthSyncHeroTest

    func testAReimportThatMissedSomethingSaysSo() {
        XCTAssertEqual(healthReimportMessage(HealthSyncResult(count: 42, incremental: false)), "Re-imported 42 readings.")
        XCTAssertEqual(
            healthReimportMessage(HealthSyncResult(count: 42, incremental: false, sleepFailed: 1, complete: false)),
            "Re-imported 42 readings (1 sleep session did not upload). Re-import again to get the rest."
        )
    }
}
