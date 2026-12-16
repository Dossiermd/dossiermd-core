import XCTest
@testable import DossierMD

final class DeviceOriginTests: XCTestCase {
    /// Bundle ids as each vendor's App Store listing publishes them.
    func testVerifiedBundleIdsUploadAsTheirProvider() {
        XCTAssertEqual(healthConnectOriginLabel("com.withings.wiScaleNG"), "Withings")
        XCTAssertEqual(healthConnectOriginLabel("com.ouraring.oura"), "Oura")
        XCTAssertEqual(healthConnectOriginLabel("com.fitbit.FitbitMobile"), "Fitbit")
        XCTAssertEqual(healthConnectOriginLabel("com.strava.stravaride"), "Strava")
        XCTAssertEqual(healthConnectOriginLabel("fi.polar.polarflow"), "Polar")
        XCTAssertEqual(healthConnectOriginLabel("fi.polar.polarbeat"), "Polar")
        for dexcom in ["com.dexcom.g7app", "com.dexcom.G6", "com.dexcom.G6.OUS.MMOL.R01",
                       "com.dexcom.dexcomone", "com.dexcom.dexcomoneplus", "com.dexcom.stelo",
                       "com.dexcom.G7"] {
            XCTAssertEqual(healthConnectOriginLabel(dexcom), "Dexcom")
        }
    }

    func testUnverifiedOrLookalikeIdsNeverUploadAsACloudProvider() {
        // The Android Withings package is not an iOS writer (App Store lookup: 0 results).
        XCTAssertNotEqual(healthConnectOriginLabel("com.withings.wiscale2"), "Withings")
        for id in ["com.example.oura", "unknown.vendor.Oura", "com.example.strava", "com.example.polar"] {
            XCTAssertEqual(healthConnectOriginLabel(id), id)
        }
        XCTAssertEqual(healthConnectOriginLabel("com.example.notes"), "Notes")
        // Display stays friendly.
        XCTAssertEqual(healthConnectAppLabel("com.example.oura"), "Oura")
    }

    func testAppleWatchBundlesAreAppleHealth() {
        XCTAssertEqual(healthConnectOriginLabel("com.apple.health.81AF6C2D-5E3B-4F7A-9C11-2B3D4E5F6A7B"), "Apple Health")
        XCTAssertEqual(healthConnectOriginLabel("com.apple.health"), "Apple Health")
        XCTAssertEqual(healthConnectOriginLabel("com.apple.Health"), "Apple Health")
        XCTAssertEqual(healthConnectOriginLabel("com.dossiermd.app"), "DossierMD")
    }

    func testSleepEntriesGroupByWriterLabelWhileSleepHoursStayOnePerNight() {
        let start = Date(timeIntervalSince1970: 1_700_000_000)
        func sample(_ writer: String?, _ from: TimeInterval, _ to: TimeInterval, _ stage: String?) -> HealthSleepSample {
            HealthSleepSample(writer: writer, start: start.addingTimeInterval(from),
                              end: start.addingTimeInterval(to), stage: stage)
        }
        let polar = healthConnectOriginLabel("fi.polar.polarflow")
        let watch = healthConnectOriginLabel("com.apple.health.81AF6C2D-5E3B-4F7A-9C11-2B3D4E5F6A7B")
        let phone = healthConnectOriginLabel("com.apple.health.0B1C2D3E-4F5A-6B7C-8D9E-0F1A2B3C4D5E")
        let rows = [
            sample(polar, 0, 3600, "deep"),
            sample(watch, 0, 3600, "rem"),
            sample(polar, 3700, 7200, "light"),
            sample(phone, 3700, 7000, "light"),  // another Apple bundle, same identity label
            sample(polar, 12000, 15000, "light"),  // > 60 min gap: a second Polar session
            sample("Notes", 0, 1000, nil),  // no asleep stage: never a session
        ]
        // Sleep entries: one session per writer LABEL, so iPhone + Watch merge as "Apple Health".
        let entries = healthSleepSessions(rows)
        XCTAssertEqual(entries.filter { $0.originApp == "Polar" }.count, 2)
        XCTAssertEqual(entries.filter { $0.originApp == "Apple Health" }.count, 1)
        XCTAssertEqual(entries.first { $0.originApp == "Apple Health" }?.stages.count, 2)
        XCTAssertFalse(entries.contains { $0.originApp == "Notes" })
        // The sleep-hours reading: every writer merged, one session per night, no origin, so two
        // apps recording one night never upload two "sleep" readings.
        let merged = healthSleepSessions(rows.map {
            HealthSleepSample(writer: nil, start: $0.start, end: $0.end, stage: $0.stage)
        })
        XCTAssertEqual(merged.count, 2)  // the 0–7200 s night and the 12000–15000 s session
        XCTAssertTrue(merged.allSatisfy { $0.originApp == nil })
    }

    func testIdenticalReadingsRetainDistinctOriginsUntilServerFiltering() {
        let start = Date(timeIntervalSince1970: 1_700_000_000)
        let a = HcSample(metricType: "weight", value: 70, unit: "kg", measuredAt: start, originApp: "vendor.a")
        let b = HcSample(metricType: "weight", value: 70, unit: "kg", measuredAt: start, originApp: "vendor.b")
        let drafts = DossierMDRepository.buildHealthDrafts(samples: [a, b], memberId: "m", overwrite: false)
        XCTAssertEqual(drafts.count, 2)
        XCTAssertEqual(Set(drafts.compactMap { $0.source_app }), Set(["vendor.a", "vendor.b"]))
        XCTAssertTrue(drafts.allSatisfy { !$0.overwrite })
    }

    func testDifferentWriterValuesAreNotCorrectionsOnACleanFirstSync() {
        let start = Date(timeIntervalSince1970: 1_700_000_000)
        let rows = [
            HcSample(metricType: "weight", value: 70, unit: "kg", measuredAt: start, originApp: "vendor.a"),
            HcSample(metricType: "weight", value: 71, unit: "kg", measuredAt: start, originApp: "vendor.b"),
        ]
        let drafts = DossierMDRepository.buildHealthDrafts(samples: rows, memberId: "m", overwrite: false)
        XCTAssertEqual(drafts.map(\.value), [70, 71])
        XCTAssertTrue(drafts.allSatisfy { !$0.overwrite })
    }

    func testSameWriterCorrectionsStillOverwriteOnACleanFirstSync() {
        let start = Date(timeIntervalSince1970: 1_700_000_000)
        let a = HcSample(metricType: "weight", value: 70, unit: "kg", measuredAt: start, originApp: "vendor.a")
        let correction = HcSample(metricType: "weight", value: 71, unit: "kg", measuredAt: start, originApp: "vendor.a")
        let b = HcSample(metricType: "weight", value: 72, unit: "kg", measuredAt: start, originApp: "vendor.b")
        let drafts = DossierMDRepository.buildHealthDrafts(samples: [a, a, correction, b], memberId: "m", overwrite: false)
        XCTAssertEqual(drafts.map(\.value), [70, 71, 72])
        XCTAssertEqual(drafts.map(\.overwrite), [true, true, false])
    }

    func testCorrectionIdentityUsesTheCappedOriginPersistedByTheServer() {
        let start = Date(timeIntervalSince1970: 1_700_000_000)
        let prefix = String(repeating: "a", count: 120)
        let rows = [
            HcSample(metricType: "weight", value: 70, unit: "kg", measuredAt: start, originApp: prefix + ".one"),
            HcSample(metricType: "weight", value: 71, unit: "kg", measuredAt: start, originApp: prefix + ".two"),
        ]
        let drafts = DossierMDRepository.buildHealthDrafts(samples: rows, memberId: "m", overwrite: false)
        XCTAssertEqual(drafts.compactMap(\.source_app), [prefix, prefix])
        XCTAssertTrue(drafts.allSatisfy(\.overwrite))
    }

    func testNilAndEmptyOriginsRemainDifferentWriters() {
        let start = Date(timeIntervalSince1970: 1_700_000_000)
        let rows = [
            HcSample(metricType: "weight", value: 70, unit: "kg", measuredAt: start),
            HcSample(metricType: "weight", value: 71, unit: "kg", measuredAt: start, originApp: ""),
        ]
        let drafts = DossierMDRepository.buildHealthDrafts(samples: rows, memberId: "m", overwrite: false)
        XCTAssertEqual(drafts.count, 2)
        XCTAssertNil(drafts[0].source_app)
        XCTAssertEqual(drafts[1].source_app, "")
        XCTAssertTrue(drafts.allSatisfy { !$0.overwrite })
    }

    func testSleepGroupingRetainsTheGapBoundaryAndOverlappingBounds() {
        let start = Date(timeIntervalSince1970: 1_700_000_000)
        let rows = [
            HealthSleepSample(writer: "Apple Health", start: start.addingTimeInterval(100),
                              end: start.addingTimeInterval(200), stage: "rem"),
            HealthSleepSample(writer: "Apple Health", start: start,
                              end: start.addingTimeInterval(3600), stage: "deep"),
            HealthSleepSample(writer: "Apple Health", start: start.addingTimeInterval(7200),
                              end: start.addingTimeInterval(8000), stage: "light"),
            HealthSleepSample(writer: "Notes", start: start, end: start.addingTimeInterval(1000), stage: "awake"),
        ]
        let sessions = healthSleepSessions(rows)
        XCTAssertEqual(sessions.count, 1)
        XCTAssertEqual(sessions[0].start, start)
        XCTAssertEqual(sessions[0].end, start.addingTimeInterval(8000))
        XCTAssertEqual(sessions[0].stages.map(\.stage), ["deep", "rem", "light"])
    }
}
