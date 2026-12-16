import Foundation
import XCTest
@testable import DossierMD

/// Patient integration-state vocabulary. Android twin: `IntegrationStatusTest.kt`;
/// web twin: `web/src/lib/integrations.test.ts`. Keep fixtures and copy identical.
///
/// CI's iOS job only builds (no test run); execute this target in Xcode on a Mac.
final class IntegrationStatusTests: XCTestCase {
    func testReportsAManualRetirementWithoutClaimingASuccessfulSync() {
        var discontinued = fixture(provider: "fitbit", status: DISCONTINUED_STATUS)
        discontinued.last_error = "Fitbit changed how apps connect, so this connection stopped on 30 October 2026."
        XCTAssertEqual(
            integrationSyncMessage(discontinued),
            "Fitbit changed how apps connect, so this connection stopped on 30 October 2026."
        )
        discontinued.last_error = nil
        XCTAssertEqual(integrationSyncMessage(discontinued), "Not syncing.")
    }

    func testShowsAVendorRetiredConnectionAsNotSyncing() {
        let s = integrationStatus(fixture(provider: "fitbit", status: DISCONTINUED_STATUS))
        XCTAssertEqual(DISCONTINUED_STATUS, "discontinued")
        XCTAssertEqual(s.label, "Not syncing")
        XCTAssertFalse(s.canSync)
    }

    func testOffersNoFitbitConnectAndSaysWhy() {
        XCTAssertEqual(
            FITBIT_RETIRED_NOTE,
            "Fitbit's Web API, which this connection uses, is turned off on 30 October 2026, so new Fitbit connections aren't offered. Fitbit data can also reach DossierMD through Health Connect, Apple Health or a Fitbit export file."
        )
        XCTAssertEqual(retiredConnectNote("fitbit", offered: true), FITBIT_RETIRED_NOTE)
        XCTAssertNil(retiredConnectNote("oura", offered: true))
    }

    func testOffersNoStravaConnectAndSaysWhyInTheTwinCopy() {
        XCTAssertEqual(
            STRAVA_RETIRED_NOTE,
            "DossierMD no longer syncs Strava, so new Strava connections aren't offered. Workouts already imported from Strava are kept, and a GPX or TCX file exported from Strava can still be imported as a workout."
        )
        XCTAssertEqual(retiredConnectNote("strava", offered: false), STRAVA_RETIRED_NOTE)
        // Once the server offers Strava again, it is a plain Beta offer.
        XCTAssertNil(retiredConnectNote("strava", offered: true))
        XCTAssertEqual(offerBetaNote("strava", "Strava", offered: true), betaNote("Strava"))
    }

    private let completedAt = "2026-09-10T08:30:00Z"
    private func fixture(
        provider: String = "polar",
        status: String = "active",
        lastSyncedAt: String? = "2026-09-10T08:30:00Z",
        readingCount: Int = 37
    ) -> IntegrationOut {
        IntegrationOut(
            id: "integration-1", provider: provider, member_id: "member-1", member_name: "Jane",
            status: status, region: nil, last_synced_at: lastSyncedAt,
            last_error: provider == "polar" ? nil : "Token expired", reading_count: readingCount
        )
    }

    func testMissingTargetPolicyNeverOffersAConnectorAndExplicitValuesArePreserved() {
        XCTAssertFalse(operatorFlagValue([:], "integration_polar"))
        XCTAssertFalse(operatorFlagValue([:], "integration_withings"))
        XCTAssertTrue(operatorFlagValue(["integration_polar": true], "integration_polar"))
        XCTAssertFalse(operatorFlagValue(["integration_polar": false], "integration_polar"))
    }

    func testAllProvidersUseDirectStatus() {
        for provider in ["polar", "withings", "oura", "fitbit", "dexcom", "strava"] {
            let row = fixture(provider: provider)
            let out = integrationStatus(row)
            XCTAssertEqual(out.label, "active")
            XCTAssertTrue(out.canSync)
            XCTAssertEqual(integrationCallbackMessage(row), "Connected \(provider) — pulled 37 reading(s).")
            XCTAssertEqual(integrationSyncMessage(row), "Synced — 37 readings.")
            XCTAssertEqual(integrationStatus(fixture(provider: provider, status: "error")).label, "error")
            XCTAssertEqual(integrationSyncMessage(fixture(provider: provider, status: "error")), "Sync failed.")
        }
    }
    func testPartialSyncIsAnError() {
        var row = fixture(status: "error")
        row.last_error = "partial: spo2"
        XCTAssertEqual(integrationStatus(row).label, "error")
        XCTAssertEqual(integrationSyncMessage(row), "Sync failed.")
    }
    func testActionsRemainMemberScoped() {
        XCTAssertEqual(connectActionLabel([fixture()], provider: "polar", name: "Polar", memberId: "member-1"), "Reconnect Polar")
        XCTAssertEqual(connectActionLabel([], provider: "polar", name: "Polar", memberId: "member-1"), "Connect Polar")
        XCTAssertEqual(connectActionLabel([fixture()], provider: "polar", name: "Polar", memberId: "member-2"), "Connect Polar")
        XCTAssertEqual(connectActionLabel([fixture()], provider: "withings", name: "Withings", memberId: "member-1"), "Connect Withings")
    }

    private func backendBetaKeys() throws -> Set<String> {
        var root = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
        for _ in 0..<8 {
            let file = root.appendingPathComponent("app/services/integration_registry.py")
            if FileManager.default.fileExists(atPath: file.path) {
                let source = try String(contentsOf: file, encoding: .utf8)
                let pattern = #"(?m)^    IntegrationDef\(\s*"([a-z_]+)"([\s\S]*?)^    \),"#
                let parser = try NSRegularExpression(pattern: pattern)
                let range = NSRange(source.startIndex..<source.endIndex, in: source)
                let calls = parser.matches(in: source, range: range)
                let counter = try NSRegularExpression(pattern: #"(?m)^    IntegrationDef\("#)
                let count = counter.numberOfMatches(in: source, range: range)
                XCTAssertGreaterThan(count, 0, "IntegrationDef parser found no calls")
                XCTAssertEqual(calls.count, count, "IntegrationDef parser is stale")
                let marker = try NSRegularExpression(pattern: #"(?m)^\s*beta=True,\s*$"#)
                return Set(calls.compactMap { call -> String? in
                    guard let bodyRange = Range(call.range(at: 2), in: source),
                          let keyRange = Range(call.range(at: 1), in: source) else { return nil }
                    let body = String(source[bodyRange])
                    let bodyNSRange = NSRange(body.startIndex..<body.endIndex, in: body)
                    return marker.firstMatch(in: body, range: bodyNSRange) == nil
                        ? nil : String(source[keyRange])
                })
            }
            root.deleteLastPathComponent()
        }
        XCTFail("Cannot locate integration_registry.py from \(#filePath)")
        throw NSError(domain: "IntegrationBetaRegistry", code: 1)
    }

    func testBetaOfferSetMatchesBackendRegistry() throws {
        XCTAssertEqual(BETA_INTEGRATIONS, try backendBetaKeys())
        for key in ["libreview", "health_connect", "samsung_health", "apple_health", "file_import", "whoop", "garmin"] {
            XCTAssertFalse(BETA_INTEGRATIONS.contains(key))
        }
    }

    func testBetaNoteMatchesWebAndAndroid() {
        for label in ["Withings", "Dexcom", "Oura", "Fitbit", "Strava", "Polar"] {
            XCTAssertEqual(
                betaNote(label),
                "Beta — this connection hasn't been checked against a real \(label) account yet. Compare your first sync with the \(label) app."
            )
        }
    }

    func testOfferNoteSkipsTheRetiredFitbitAndStravaOffers() {
        for (key, label) in [("withings", "Withings"), ("dexcom", "Dexcom"), ("oura", "Oura"), ("polar", "Polar")] {
            XCTAssertEqual(offerBetaNote(key, label, offered: true), betaNote(label))
        }
        XCTAssertNil(offerBetaNote("fitbit", "Fitbit", offered: true))
        XCTAssertNil(offerBetaNote("strava", "Strava", offered: false))
        XCTAssertNil(offerBetaNote("libreview", "LibreView", offered: true))
    }

    func testBetaDecodesTrueFalseAndOlderCachedResponses() throws {
        let base = #"{"id":"int-1","provider":"polar","member_id":"mem-1","status":"active"}"#
        let prefix = String(base.dropLast())
        for (suffix, expected) in [(#", "beta":true}"#, true), (#", "beta":false}"#, false), ("}", false)] {
            let row = try JSONDecoder().decode(IntegrationOut.self, from: Data((prefix + suffix).utf8))
            XCTAssertEqual(row.beta, expected)
        }
    }

    func testOuraWorkoutUpgradeIsOfferedOnlyWhileTheGrantCannotReadWorkouts() {
        var blocked = fixture(provider: "oura", status: "active")
        blocked.unavailable = ["workout"]
        XCTAssertEqual(connectActionLabel([blocked], provider: "oura", name: "Oura", memberId: "member-1"),
                       "Reconnect to add workouts")
        XCTAssertEqual(connectActionLabel([blocked], provider: "oura", name: "Oura", memberId: "member-2"),
                       "Connect Oura")
        for missing in [[], ["vO2_max"], nil] as [[String]?] {
            var granted = blocked
            granted.unavailable = missing
            XCTAssertNotEqual(connectActionLabel([granted], provider: "oura", name: "Oura", memberId: "member-1"),
                              "Reconnect to add workouts")
        }
        // A stale pre-existing duplicate row can't keep the nudge once the reused row reads workouts.
        var reused = blocked
        reused.unavailable = []
        XCTAssertNotEqual(connectActionLabel([reused, blocked], provider: "oura", name: "Oura", memberId: "member-1"),
                          "Reconnect to add workouts")
    }
    func testPolarExerciseHistoryCopyIsExact() {
        XCTAssertEqual(POLAR_HISTORY_NOTE, "Polar shares only exercises uploaded to Flow in the last 30 days and after connecting here. Earlier exercise history is unavailable.")
    }

    func testCloudPrecedenceCopyNamesOnlyCoveredKinds() {
        let cases: [(String, String, String)] = [
            ("withings", "Withings", "weight, height, body composition, blood pressure, SpO₂, temperature and VO₂ max"),
            ("dexcom", "Dexcom", "glucose readings"),
            ("oura", "Oura", "heart rate, resting heart rate, HRV, SpO₂, breathing rate, temperature deviation, VO₂ max, sleep and workouts"),
            ("fitbit", "Fitbit", "weight, BMI, resting heart rate, HRV, SpO₂, breathing rate and VO₂ max"),
            ("strava", "Strava", "workouts"),
            ("polar", "Polar", "heart rate, SpO₂, temperature, sleep and workouts"),
        ]
        for (provider, label, kinds) in cases {
            let note = "While \(label) is connected here, it can supply \(kinds). In Apple Health, while this connection covers these kinds and dates, the matching phone readings may be skipped. Everything else still syncs."
            XCTAssertEqual(cloudPrecedenceNote(provider), note)
            XCTAssertEqual(cloudPrecedenceNote(provider, status: "active"), note)
            XCTAssertEqual(cloudPrecedenceErrorNote(provider, status: "error"),
                           "This connection is failing, so its \(kinds) may be missing for now. For the same \(label) data in Apple Health, while this connection covers these kinds and dates, the matching phone readings may be skipped. To use Apple Health instead, remove this connection. Readings skipped meanwhile can be restored with Re-import.")
            XCTAssertNil(cloudPrecedenceErrorNote(provider, status: "active"))
            XCTAssertEqual(cloudPrecedenceNote(provider, status: "error"), note)
            XCTAssertNil(cloudPrecedenceNote(provider, status: "disabled"))
            XCTAssertNil(cloudPrecedenceErrorNote(provider, status: "disabled"))
            XCTAssertFalse(cloudPrecedenceErrorNote(provider, status: "error")!.lowercased().contains("reconnect"))
            // A retired connection covers nothing: no precedence copy, and never "reconnect".
            XCTAssertNil(cloudPrecedenceNote(provider, status: DISCONTINUED_STATUS))
            XCTAssertNil(cloudPrecedenceErrorNote(provider, status: DISCONTINUED_STATUS))
        }
        XCTAssertNil(cloudPrecedenceNote("libreview"))
    }

    func testOpensOnlyAnHttpsConnectLink() {
        let vectors: [(String, Bool)] = [
            ("https://www.fitbit.com/oauth2/authorize?client_id=x&state=y", true),
            ("HTTPS://cloud.ouraring.com/oauth/authorize", true),
            ("https://flow.polar.com:443/oauth2/authorization", true),
            ("http://www.fitbit.com/oauth2/authorize", false),
            ("javascript:alert(document.cookie)", false),
            (" https://www.fitbit.com/", false),
            ("https://www.fitbit.com/\nx", false),
            ("https:///path", false),
            ("https://", false),
            ("intent://scan/#Intent;scheme=zxing;end", false),
            ("dossiermd://oauth?code=1", false),
            ("", false),
        ]
        for (raw, ok) in vectors {
            XCTAssertEqual(safeAuthorizeUrl(raw) != nil, ok, raw)
        }
    }
}
