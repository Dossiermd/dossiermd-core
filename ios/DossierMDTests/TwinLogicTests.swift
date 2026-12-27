import XCTest
@testable import DossierMD

/// Unit tests for the pure client-side "twin" logic — the math that CLAUDE.md requires
/// to stay byte-identical between the web SPA (web/src/lib), the Android Compose app,
/// and this iOS app. These assert the shared contract (the same values the web vitest
/// twins and Android TwinLogicTest assert), so a divergence on any side is caught in CI.
/// See android/app/src/test/java/com/dossiermd/TwinLogicTest.kt — kept in lockstep.
final class TwinLogicTests: XCTestCase {

    // TWIN: Android TwinLogicTest; server mmol/L consensus counts and flat-segment ownership.
    func testGlucoseConsensusEdgesMatchCountsAndFlatTimeSegments() throws {
        struct Vector: Decodable { let unit: String; let values: [Double]; let indices: [Int] }
        struct Fixture: Decodable { let consensus: [Vector] }
        let url = try XCTUnwrap(Bundle(for: type(of: self)).url(forResource: "measurement_summary_policy_v1", withExtension: "json"))
        let fixture = try JSONDecoder().decode(Fixture.self, from: Data(contentsOf: url))
        let vector = try XCTUnwrap(fixture.consensus.first { $0.unit == "mmol/L" })
        func row(_ value: Double, _ time: String) throws -> MeasurementOut {
            let json = #"{"id":"g","member_id":"p","metric_type":"blood_glucose","value":\#(value),"unit":"mmol/L","measured_at":"\#(time)","source":"device"}"#
            return try JSONDecoder().decode(MeasurementOut.self, from: Data(json.utf8))
        }
        for (value, expected) in zip(vector.values, vector.indices) {
            XCTAssertEqual(glucoseBandIndex(value), expected)
            let rows = try [row(value, "2026-10-16T08:00:00Z"), row(value, "2026-10-16T08:15:00Z")]
            let weights = try XCTUnwrap(timeWeightedTir(rows))
            for (index, fraction) in weights.enumerated() { XCTAssertEqual(fraction, index == expected ? 1 : 0, accuracy: 1e-12) }
        }
        XCTAssertEqual(glucoseBandCounts(vector.values), [1, 2, 2, 2, 1])
        for (a, b) in [(3.9, 13.9), (13.9, 3.9)] {
            let rows = try [row(a, "2026-10-16T08:00:00Z"), row(b, "2026-10-16T09:00:00Z")]
            let weights = try XCTUnwrap(timeWeightedTir(rows))
            XCTAssertEqual(weights[2], 0.61, accuracy: 1e-12)
            XCTAssertEqual(weights[3], 0.39, accuracy: 1e-12)
        }
    }

    // TWIN: Android TwinLogicTest; the server's mg/dL consensus vectors.
    func testGlucoseConsensusEdgesInMgPerDl() throws {
        struct Vector: Decodable { let unit: String; let values: [Double]; let indices: [Int] }
        struct Fixture: Decodable { let consensus: [Vector] }
        let url = try XCTUnwrap(Bundle(for: type(of: self)).url(forResource: "measurement_summary_policy_v1", withExtension: "json"))
        let fixture = try JSONDecoder().decode(Fixture.self, from: Data(contentsOf: url))
        let vector = try XCTUnwrap(fixture.consensus.first { $0.unit == "mg/dL" })
        XCTAssertEqual(vector.values.map { glucoseBandIndex($0, "mg/dL") }, vector.indices)
        XCTAssertEqual(glucoseBandCounts(vector.values, "mg/dL"), [1, 2, 2, 2, 1])
        // 70 mg/dL is stored in mmol/L and comes back as 69.99999999999999, which is "Low".
        let edges: [Double] = [54, 70, 180, 250]
        let rows = try edges.map { edge in
            let canonical = try XCTUnwrap(metricValueOrNull("blood_glucose", edge, "mg/dL", "mmol/L"))
            let json = #"{"id":"g","member_id":"p","metric_type":"blood_glucose","value":\#(edge),"unit":"mg/dL","canonical_value":\#(canonical),"canonical_unit":"mmol/L","canonical_status":"ready","canonical_version":1,"measured_at":"2026-10-16T08:00:00Z","source":"manual"}"#
            return try JSONDecoder().decode(MeasurementOut.self, from: Data(json.utf8))
        }
        let shown = normaliseGlucoseRows(rows, "mg/dL").map(\.value)
        XCTAssertEqual(shown, edges)
        XCTAssertEqual(shown.map { glucoseBandIndex($0, "mg/dL") }, [1, 2, 2, 3])
    }

    // TWIN: web units.test.ts ↔ Android TwinLogicTest.
    func testIntervalScalesAreTheTemperatures() {
        let vectors: [(String, String?, Bool)] = [
            ("temperature", "°C", true), ("temperature", "°F", true), ("temperature", nil, true),
            ("other", "°F", true), ("other", "celsius", true), ("other", "", false), ("other", nil, false), ("other", "ml", false),
            ("weight", "kg", false), ("blood_glucose", "mg/dL", false), ("heart_rate", "bpm", false),
        ]
        for (metric, unit, expected) in vectors { XCTAssertEqual(isIntervalScale(metric, unit), expected, "\(metric) \(unit ?? "nil")") }
    }

    func testMeasurementMidnightGapsAndRepeatsUseTheFirstLegalInstant() throws {
        let f = ISO8601DateFormatter()
        let vectors = [
            ["2012-09-21", "Asia/Gaza", "2012-09-20T21:00:00Z", "2012-09-21T22:00:00Z"],
            ["2018-11-03", "America/Sao_Paulo", "2018-11-03T03:00:00Z", "2018-11-04T03:00:00Z"],
            ["2018-11-04", "America/Sao_Paulo", "2018-11-04T03:00:00Z", "2018-11-05T02:00:00Z"]
        ]
        for v in vectors {
            let w = measurementFetchBounds(TimeRangeSel(preset: "custom", start: v[0], end: v[0]), zone: try XCTUnwrap(TimeZone(identifier: v[1])))
            XCTAssertEqual(w.startInstant, try XCTUnwrap(f.date(from: v[2])))
            XCTAssertEqual(w.endExclusiveInstant, try XCTUnwrap(f.date(from: v[3])))
        }
    }
    // TWIN: web rollup.test.ts ↔ Android TwinLogicTest.kt: interior UTC
    // buckets plus exact edge slices, on the shared literal vectors. Authored, unexecuted.
    func testBucketPlansUseSharedVectors() throws {
        struct Sel: Decodable { let preset: String; let start: String?; let end: String? }
        struct Edge: Decodable { let day: String; let hour: Int; let start: String; let end: String }
        struct Interior: Decodable { let count: Int; let first: String; let last: String }
        struct Plan: Decodable { let start: String; let end: String; let edges: [Edge]; let interior: Interior }
        struct Win: Decodable { let start: String; let end: String }
        struct Vector: Decodable { let name: String; let tz: String; let sel: Sel; let now: String; let grain: String; let window: Win; let plan: Plan }
        let url = try XCTUnwrap(Bundle(for: type(of: self)).url(forResource: "measurement_bucket_plans_v1", withExtension: "json"))
        let vectors = try JSONDecoder().decode([Vector].self, from: Data(contentsOf: url))
        let f = ISO8601DateFormatter()
        func ms(_ iso: String) throws -> Int64 { Int64(try XCTUnwrap(f.date(from: iso)).timeIntervalSince1970 * 1000) }
        for v in vectors {
            let win = clampMeasurementWindow(measurementFetchBounds(
                TimeRangeSel(preset: v.sel.preset, start: v.sel.start, end: v.sel.end),
                zone: try XCTUnwrap(TimeZone(identifier: v.tz)), now: try XCTUnwrap(f.date(from: v.now))
            ), maxDays: bucketMaxDays)
            XCTAssertEqual(win.startInstant, try XCTUnwrap(f.date(from: v.window.start)), v.name)
            XCTAssertEqual(win.endExclusiveInstant, try XCTUnwrap(f.date(from: v.window.end)), v.name)
            let grain = grainForSpan(win.calendarDays ?? bucketMaxDays + 1)
            XCTAssertEqual(v.grain, grain.rawValue, v.name)
            let plan = bucketPlan(win, grain: grain)
            XCTAssertEqual(v.plan.start, plan.start, v.name)
            XCTAssertEqual(v.plan.end, plan.end, v.name)
            XCTAssertEqual(try v.plan.edges.map { BucketEdge(day: $0.day, hour: $0.hour, startMs: try ms($0.start), endMs: try ms($0.end)) }, plan.edges, v.name)
            // Every bucket the bucket plan's dates can return: only the ones the window holds whole stay.
            let step: Int64 = grain == .hour ? 3_600_000 : 86_400_000
            var t = try ms("\(plan.start)T00:00:00Z")
            let stop = try ms("\(plan.end)T00:00:00Z") + 86_400_000
            var interior: [Int64] = []
            while t < stop {
                let stamp = f.string(from: Date(timeIntervalSince1970: Double(t) / 1000))
                let hour = Int(stamp.dropFirst(11).prefix(2))!
                let bucket = MeasurementDailyOut(member_id: "m", metric_type: "heart_rate", day: String(stamp.prefix(10)),
                                                 grain: grain.rawValue, hour: grain == .hour ? hour : -1, count: 1)
                if bucketWithin(bucket, win) { interior.append(t) }
                t += step
            }
            XCTAssertEqual(v.plan.interior.count, interior.count, v.name)
            XCTAssertEqual(try ms(v.plan.interior.first), interior.first, v.name)
            XCTAssertEqual(try ms(v.plan.interior.last), interior.last, v.name)
        }
    }
    func testEdgeBucketsComeFromTheirSliceAndStampInsideTheWindow() throws {
        let f = ISO8601DateFormatter()
        let win = measurementFetchBounds(TimeRangeSel(preset: "1y"), zone: try XCTUnwrap(TimeZone(identifier: "Asia/Kathmandu")),
                                         now: try XCTUnwrap(f.date(from: "2026-10-16T12:00:00Z")))
        let plan = bucketPlan(win, grain: .day)
        let json = Data(#"{"member_id":"m","metric_type":"blood_pressure","unit":"mmHg","n":4,"n_total":5,"excluded_unconvertible":1,"mean":120,"min":110,"max":130,"first":112,"last":128,"value2":{"n":4,"mean":80,"min":70,"max":90,"first":72,"last":88}}"#.utf8)
        let summary = try JSONDecoder().decode(SeriesSummaryOut.self, from: json)
        let first = edgeBucket(summary, try XCTUnwrap(plan.edges.first), grain: .day)
        XCTAssertEqual("2025-10-16", first.day)
        XCTAssertEqual(4, first.count)
        XCTAssertEqual(480, first.total)
        XCTAssertEqual(80, first.value2_mean)
        // Midday of the first UTC day precedes Kathmandu's 18:15Z midnight: the stamp moves inside.
        let point = try XCTUnwrap(bucketToPoint(first, within: win))
        XCTAssertEqual(measurementInstant(point.measured_at), f.date(from: "2025-10-16T18:15:00Z"))
        var whole = first
        whole.day = "2026-01-10"
        XCTAssertEqual("2026-01-10T12:00:00Z", bucketToPoint(whole, within: win)?.measured_at)
        var partial = first
        partial.day = "2026-10-16"
        partial.count = 9
        XCTAssertEqual(["2025-10-16", "2026-01-10"], windowBuckets([partial, whole], win, [first]).map { $0.day })
    }
    // TWIN: web timeRange.test.ts ↔ Android TwinLogicTest.kt. Authored, unexecuted.
    func testMeasurementWindowsUseSharedCivilDayVectors() throws {
        struct Vector: Decodable { let date: String; let tz: String; let start: String; let end: String; let hours: Int }
        let url = try XCTUnwrap(Bundle(for: type(of: self)).url(forResource: "measurement_windows_v1", withExtension: "json"))
        let vectors = try JSONDecoder().decode([Vector].self, from: Data(contentsOf: url))
        let formatter = ISO8601DateFormatter()
        for v in vectors {
            let zone = try XCTUnwrap(TimeZone(identifier: v.tz))
            let w = measurementFetchBounds(TimeRangeSel(preset: "custom", start: v.date, end: v.date), zone: zone)
            XCTAssertEqual(w.startInstant, try XCTUnwrap(formatter.date(from: v.start)))
            XCTAssertEqual(w.endExclusiveInstant, try XCTUnwrap(formatter.date(from: v.end)))
            XCTAssertEqual(w.endExclusiveInstant.timeIntervalSince(w.startInstant), Double(v.hours * 3600))
            XCTAssertEqual(w.calendarDays, 1)
            XCTAssertFalse(w.contains(w.startInstant.addingTimeInterval(-0.000001)))
            XCTAssertTrue(w.contains(w.startInstant))
            XCTAssertTrue(w.contains(w.endExclusiveInstant.addingTimeInterval(-0.000001)))
            XCTAssertFalse(w.contains(w.endExclusiveInstant))
        }
    }
    // TWIN: web measurementRead.test.ts ↔ Android TwinLogicTest.kt ↔ viewer series.test.ts
    // (one account display unit on every client). Authored, unexecuted.
    func testMeasurementDisplayUnitUsesSharedVectors() throws {
        struct Vector: Decodable { let metric: String; let system: String?; let country: String?; let temperature_unit: String?; let unit: String? }
        let url = try XCTUnwrap(Bundle(for: type(of: self)).url(forResource: "measurement_display_unit_v1", withExtension: "json"))
        let vectors = try JSONDecoder().decode([Vector].self, from: Data(contentsOf: url))
        XCTAssertGreaterThan(vectors.count, 10)
        for v in vectors {
            XCTAssertEqual(measurementDisplayUnit(v.metric, v.system, v.country, v.temperature_unit), v.unit, "\(v)")
        }
    }
    func testMeasurementPresetsCountAccountDaysAcrossBothDstChanges() throws {
        let formatter = ISO8601DateFormatter()
        let london = try XCTUnwrap(TimeZone(identifier: "Europe/London"))
        let vectors: [(String, String, String, String, String, Int)] = [
            ("7d", "2026-03-23", "2026-03-23T00:00:00Z", "2026-03-29T23:00:00Z", "2026-03-29T12:00:00Z", 7),
            ("14d", "2026-03-16", "2026-03-16T00:00:00Z", "2026-03-29T23:00:00Z", "2026-03-29T12:00:00Z", 14),
            ("30d", "2026-02-28", "2026-02-28T00:00:00Z", "2026-03-29T23:00:00Z", "2026-03-29T12:00:00Z", 30),
            ("7d", "2026-10-19", "2026-10-18T23:00:00Z", "2026-10-26T00:00:00Z", "2026-10-25T12:00:00Z", 7),
            ("14d", "2026-10-12", "2026-10-11T23:00:00Z", "2026-10-26T00:00:00Z", "2026-10-25T12:00:00Z", 14),
            ("30d", "2026-09-26", "2026-09-25T23:00:00Z", "2026-10-26T00:00:00Z", "2026-10-25T12:00:00Z", 30)
        ]
        for v in vectors {
            let w = measurementFetchBounds(TimeRangeSel(preset: v.0), zone: london, now: try XCTUnwrap(formatter.date(from: v.4)))
            XCTAssertEqual(w.startDate, v.1)
            XCTAssertEqual(w.startInstant, try XCTUnwrap(formatter.date(from: v.2)))
            XCTAssertEqual(w.endExclusiveInstant, try XCTUnwrap(formatter.date(from: v.3)))
            XCTAssertEqual(w.calendarDays, v.5)
        }
        let w = measurementFetchBounds(TimeRangeSel(preset: "14d"), zone: try XCTUnwrap(TimeZone(identifier: "Pacific/Auckland")), now: try XCTUnwrap(formatter.date(from: "2026-10-15T12:00:00Z")))
        XCTAssertEqual(w.startDate, "2026-10-03"); XCTAssertEqual(w.endDate, "2026-10-16")
        XCTAssertEqual(w.startInstant, try XCTUnwrap(formatter.date(from: "2026-10-02T11:00:00Z")))
        XCTAssertEqual(w.endExclusiveInstant, try XCTUnwrap(formatter.date(from: "2026-10-16T11:00:00Z")))
        XCTAssertNil(measurementBucketBounds(w))
    }
    func testMeasurementClampAllTransportAndDeviceFallback() throws {
        let f = ISO8601DateFormatter()
        let w = measurementFetchBounds(TimeRangeSel(preset: "custom", start: "2026-10-25", end: "2026-10-01"), zone: try XCTUnwrap(TimeZone(identifier: "Europe/London")), now: try XCTUnwrap(f.date(from: "2026-09-26T12:00:00Z")))
        XCTAssertEqual(w.calendarDays, 25); XCTAssertEqual(w.startDate, "2026-10-01")
        let c = clampMeasurementWindow(w, maxDays: 7)
        XCTAssertEqual(c.startInstant, try XCTUnwrap(f.date(from: "2026-10-18T23:00:00Z")))
        XCTAssertEqual(c.endExclusiveInstant, try XCTUnwrap(f.date(from: "2026-10-26T00:00:00Z")))
        XCTAssertEqual(c.calendarDays, 7)
        XCTAssertEqual(c.startInstant, clampMeasurementWindow(c, maxDays: 30).startInstant)
        XCTAssertTrue(c.contains(try XCTUnwrap(f.date(from: "2026-10-25T00:30:00Z"))))
        XCTAssertTrue(c.contains(try XCTUnwrap(f.date(from: "2026-10-25T01:30:00Z"))))
        XCTAssertNil(measurementBucketBounds(c))
        let all = measurementFetchBounds(TimeRangeSel(preset: "all"), zone: try XCTUnwrap(TimeZone(identifier: "UTC")), now: try XCTUnwrap(f.date(from: "2026-10-16T12:00:00Z")))
        XCTAssertEqual(all.startInstant, try XCTUnwrap(f.date(from: "1900-01-01T00:00:00Z")))
        XCTAssertEqual(all.endExclusiveInstant, try XCTUnwrap(f.date(from: "2026-10-17T00:00:00Z")))
        XCTAssertNil(all.calendarDays)
        XCTAssertEqual(measurementBucketBounds(all)?.start, "1900-01-01")
        XCTAssertEqual(measurementBucketBounds(all)?.end, "2026-10-16")
        let device = NSTimeZone.default
        let previous = DateFormatPrefs.context
        let account = DateFormatPrefs.timeZone
        defer {
            NSTimeZone.default = device
            DateFormatPrefs.apply(AccountFormatPreferences(country: previous.country, date_style: previous.dateStyle,
                time_style: previous.timeStyle, timezone: account))
        }
        NSTimeZone.default = try XCTUnwrap(TimeZone(identifier: "Asia/Kathmandu"))
        // No account zone: the device display runtime supplies it (the account format context
        // captures the runtime when applied, so changing the process default alone is not seen).
        DateFormatPrefs.apply(AccountFormatPreferences(), runtime: DisplayRuntime(locale: "en-US", timezone: "Asia/Kathmandu"))
        let local = measurementFetchBounds(TimeRangeSel(preset: "custom", start: "2026-10-16", end: "2026-10-16"))
        XCTAssertEqual(local.startInstant, try XCTUnwrap(f.date(from: "2026-10-15T18:15:00Z")))
        XCTAssertEqual(local.endExclusiveInstant, try XCTUnwrap(f.date(from: "2026-10-16T18:15:00Z")))
        let empty = try measurementRequestBounds()
        XCTAssertNil(empty.start); XCTAssertNil(empty.end); XCTAssertEqual(empty.tz, "Asia/Kathmandu")
        let dates = try measurementRequestBounds(start: "2026-10-16", end: "2026-10-16")
        XCTAssertEqual(f.date(from: dates.start!), local.startInstant)
        XCTAssertEqual(f.date(from: dates.end!), local.endExclusiveInstant)
        let span = try measurementRequestBounds(start: "2026-10-16T01:00:00+05:45", end: "2026-10-16T02:00:00.123456+05:45")
        XCTAssertEqual(span.start, "2026-10-16T01:00:00+05:45")
        XCTAssertEqual(span.end, "2026-10-16T02:00:00.123456+05:45")
    }
    // Policy twins: web nav.test.ts / settingsSections.test.ts ↔ Android TwinLogicTest /
    // ShellNavigationTest. The fixture is literal baseline data, never derived from this registry.
    private struct SettingsNavigationFixture: Decodable {
        struct Section: Decodable { let id: String; let label: String }
        struct Leaf: Decodable {
            let id: String
            let web: String?
            let android: String?
            let ios: String?
            let placement: String
            let registry: [String]
            let journey: String
            let reason: String?
        }
        struct UsageCase: Decodable {
            let id: String
            let member_seats: Int
            let members_used: Int
            let user_seats: Int
            let users_used: Int
            let soloMembers: Bool
            let soloUsers: Bool
            var usage: UsageOut {
                UsageOut(members_used: members_used, member_seats: member_seats,
                         users_used: users_used, user_seats: user_seats)
            }
        }
        let sections: [Section]
        let leaves: [Leaf]
        let hideable_keys: [String]
        let existing_hidden: [String]
        let starter_simulation_visible_optional: [String]
        let usage_cases: [UsageCase]
    }

    private func settingsNavigationFixture() throws -> SettingsNavigationFixture {
        let url = try XCTUnwrap(Bundle(for: TwinLogicTests.self).url(
            forResource: "settings_navigation_v1", withExtension: "json"
        ))
        return try JSONDecoder().decode(SettingsNavigationFixture.self, from: Data(contentsOf: url))
    }

    func testSettingsSectionsMatchAllTenLabelsAndBoundedArguments() throws {
        let sections = try settingsNavigationFixture().sections
        XCTAssertEqual(sections.count, 10)
        XCTAssertEqual(SETTINGS_SECTIONS.map(\.id), sections.map(\.id))
        XCTAssertEqual(SETTINGS_SECTIONS.map(\.label), sections.map(\.label))
        for section in sections {
            XCTAssertEqual(settingsSectionForArg(section.id)?.id, section.id)
            XCTAssertEqual(settingsSectionForArg(section.id)?.label, section.label)
        }
        XCTAssertEqual(settingsSectionForArg("email-in")?.id, "notifications")
        let invalidArguments: [String?] = [nil, "", "../../security", "#profile", "Profile", " profile", "future-section"]
        for arg in invalidArguments {
            XCTAssertNil(settingsSectionForArg(arg))
        }
    }

    func testAllCurrentRegistryLeavesHaveAnEntryPoint() throws {
        let fixture = try settingsNavigationFixture()
        let expected = fixture.leaves.filter { $0.registry.contains("ios") }
        let actual = Set(navGroups.flatMap(\.dests).flatMap { dest in
            dest.hub.isEmpty ? [dest.route] : dest.hub.map(\.route)
        })
        XCTAssertEqual(actual, Set(expected.compactMap(\.ios)))
        XCTAssertEqual(actual.count, expected.count)
        for leaf in fixture.leaves {
            XCTAssertFalse(leaf.journey.isEmpty, leaf.id)
            if leaf.web == nil || leaf.android == nil || leaf.ios == nil {
                XCTAssertFalse((leaf.reason ?? "").isEmpty, leaf.id)
            }
        }
        for leaf in expected {
            let route = try XCTUnwrap(leaf.ios)
            let dest = try XCTUnwrap(navGroups.flatMap(\.dests).first { dest in
                dest.hub.isEmpty ? dest.route == route : dest.hub.contains { $0.route == route }
            })
            XCTAssertEqual(dest.placement.rawValue, leaf.placement, route)
            XCTAssertTrue(dest.visible { _ in true }) // Existing consumers remain unchanged.
        }
        XCTAssertEqual(
            Set(navGroups.flatMap(\.dests).filter { $0.placement == .pinned }.map(\.route)),
            Set(["settings", "help"])
        )
        XCTAssertEqual(Dest.ApiKeys.placement, .utility)
        XCTAssertEqual(fixture.leaves.first { $0.id == "intimacy_log" }?.ios, "intimacy")
    }

    func testHideableKeysAreUnchangedAcrossClients() throws {
        let expected = try settingsNavigationFixture().hideable_keys
        XCTAssertEqual(Set(HIDEABLE_FEATURES.map(\.key)), Set(expected))
        XCTAssertEqual(HIDEABLE_FEATURES.count, expected.count)
    }

    func testLoadingUsageHidesNothing() {
        XCTAssertFalse(soloMembers(nil))
        XCTAssertFalse(soloUsers(nil))
        XCTAssertTrue(navGroups.flatMap(\.dests).allSatisfy {
            navItemAvailable($0, { _ in true }, soloMembers(nil), soloUsers(nil))
        })
        XCTAssertEqual(navItemLabel(.People, { _ in true }, false), "People")
    }

    func testDowngradeKeepsExistingManagement() throws {
        for row in try settingsNavigationFixture().usage_cases {
            let members = soloMembers(row.usage)
            let users = soloUsers(row.usage)
            XCTAssertEqual(members, row.soloMembers, row.id)
            XCTAssertEqual(users, row.soloUsers, row.id)
            XCTAssertEqual(navItemAvailable(.Caregiver, { _ in true }, members, users), !row.soloMembers)
            XCTAssertEqual(navItemAvailable(.Users, { _ in true }, members, users), !row.soloUsers)
            XCTAssertEqual(navItemAvailable(.Connections, { _ in true }, members, users), !(members && users))
            XCTAssertTrue(navItemAvailable(.Sharing, { _ in true }, members, users))
            XCTAssertEqual(navItemLabel(.People, { _ in true }, members), members ? "My profile" : "People")
        }
    }

    func testOperatorOffWinsOverPersonallyVisible() {
        let flags = ["medications": false, "supplements": false, "connections": false, "support": false]
        let flagOn: (String) -> Bool = { operatorFlagValue(flags, $0) }
        for dest in [Dest.MedsHub, .Connections, .Support] {
            XCTAssertFalse(navItemAvailable(dest, flagOn, false, false))
        }
    }

    func testSingleEnabledRegimenChildHasItsOwnLabel() {
        for (key, label) in [("medications", "Medications"), ("supplements", "Supplements"), ("treatments", "Treatment cycles")] {
            XCTAssertEqual(navItemLabel(.MedsHub, { $0 == key }, false), label)
            let projected = primaryNavGroups({ $0 == key }, false, false)
                .flatMap(\.dests).first { $0.route == key }
            XCTAssertEqual(projected?.label, label)
            XCTAssertEqual(projected?.hub.count, 0)
        }
        XCTAssertEqual(navItemLabel(.MedsHub, { _ in true }, false), "Regimen")
        XCTAssertFalse(navItemAvailable(.MedsHub, { _ in false }, false, false))
    }

    func testTreatmentCyclesStillAnswersToItsOldNameInSearch() {
        XCTAssertTrue(navAliasMatches("treatments", "treatments"))
        XCTAssertFalse(navAliasMatches("medications", "treatments"))
    }

    func testTreatmentCyclesIsARegimenChildInTheNav() {
        XCTAssertEqual(Dest.MedsHub.hub.map(\.route), ["medications", "supplements", "treatments"])
        XCTAssertFalse(navGroups.flatMap(\.dests).contains(.Treatments))
        XCTAssertEqual(flagByRoute["treatments"], "treatments")
    }

    func testRegimenKeepsOnlyEnabledChildrenWhenItsOwnRouteIsOff() {
        let flagOn: (String) -> Bool = { $0 == "supplements" || $0 == "treatments" }
        XCTAssertEqual(navItemLabel(.MedsHub, flagOn, false), "Regimen")
        XCTAssertEqual(Dest.MedsHub.hub.filter { flagOn($0.flag) }.map(\.route), ["supplements", "treatments"])
    }

    func testTreatmentCyclesPointerKeepsTheSharedWording() {
        XCTAssertEqual(TREATMENT_CYCLES_POINTER, "On a repeating course of chemo, biologics or infusions? Track it in Treatment cycles.")
    }

    func testPrimaryPolicyPreservesHiddenPreferencesAndTheCanonicalRegistry() throws {
        let fixture = try settingsNavigationFixture()
        let hidden = fixture.existing_hidden
        let before = navGroups.flatMap(\.dests)
        let groups = primaryNavGroups({ !hidden.contains($0) }, true, true)
        let routes = groups.flatMap(\.dests).map(\.route)
        for route in ["cycle", "journal", "caregiver", "connections", "users", "audit", "settings", "help"] {
            XCTAssertFalse(routes.contains(route), route)
        }
        XCTAssertTrue(routes.contains("measurements"))
        XCTAssertTrue(groups.allSatisfy { !$0.dests.isEmpty })
        XCTAssertTrue(groups.flatMap(\.dests).allSatisfy { $0.placement == .primary })
        XCTAssertEqual(hidden, fixture.existing_hidden)
        XCTAssertEqual(navGroups.flatMap(\.dests), before)
        XCTAssertEqual(Dest.People.label, "People")
        XCTAssertEqual(Dest.MedsHub.hub.count, 3)
        XCTAssertEqual(flagByRoute["cycle"], "cycle")
    }

    func testStarterSimulationUsesNativeAliasesWithoutChangingDefaults() throws {
        let fixture = try settingsNavigationFixture()
        let hidden = fixture.hideable_keys.filter { !fixture.starter_simulation_visible_optional.contains($0) }
        let flagOn: (String) -> Bool = { !hidden.contains($0) }
        XCTAssertEqual(
            primaryNavGroups(flagOn, true, true).flatMap(\.dests).map { navItemLabel($0, flagOn, true) },
            ["Me", "Dashboard", "Search", "My profile", "Measurements", "Medications", "Documents", "Medical history", "Calendar", "Your data"]
        )
    }

    // Shared with web/src/lib/countryFormats.test.ts ↔ Android TwinLogicTest.kt.
    // Static policy only; the same rows are also renderer vectors.
    private struct AccountFormatFixture: Decodable {
        let version: Int
        let rows: [FormatVector]
    }
    private struct FormatVector: Decodable {
        struct Preferences: Decodable {
            let country: String?
            let date_style: String?
            let time_style: String?
            let timezone: String?
        }
        struct Runtime: Decodable {
            let locale: String
            let timezone: String
        }
        let id: String
        let preferences: Preferences
        let runtime: Runtime
        let value: String?
        let kind: String
        let now: String
        let expected: String
        let date_order: String
        let hour_cycle: String
    }

    // Renderer twins: web countryFormats.test.ts ↔ Android TwinLogicTest.kt.
    func testAccountFormatRendererVectors() throws {
        let url = try XCTUnwrap(Bundle(for: TwinLogicTests.self).url(forResource: "account_format_v1", withExtension: "json"))
        let fixture = try JSONDecoder().decode(AccountFormatFixture.self, from: Data(contentsOf: url))
        for row in fixture.rows { XCTAssertEqual(try runFormatVector(row), row.expected, row.id) }
    }

    private func runFormatVector(_ row: FormatVector) throws -> String {
        let p = row.preferences
        let context = resolveFormatContext(AccountFormatPreferences(country: p.country, date_style: p.date_style,
            time_style: p.time_style, timezone: p.timezone), DisplayRuntime(locale: row.runtime.locale, timezone: row.runtime.timezone))
        XCTAssertEqual(context.dateOrder, row.date_order, row.id)
        XCTAssertEqual(context.hourCycle, row.hour_cycle, row.id)
        let value = row.value ?? ""
        let now = try XCTUnwrap(isoMillis(row.now))
        switch row.kind {
        case "date": return fmtDate(value, context: context)
        case "dateTime": return fmtDateTime(value, context: context)
        case "clock": return fmtTime(value, context: context)
        case "shortDay": return fmtShortDay(try XCTUnwrap(isoMillis(value)), nowMs: now, context: context)
        case "today": return todayAt(now, context: context)
        default: throw NSError(domain: "Unknown format vector kind", code: 1)
        }
    }

    func testAccountFormatPolicyResourceMatchesAllCountries() throws {
        let url = try XCTUnwrap(Bundle(for: TwinLogicTests.self).url(forResource: "account_format_v1", withExtension: "json"))
        let fixture = try JSONDecoder().decode(AccountFormatFixture.self, from: Data(contentsOf: url))
        XCTAssertEqual(fixture.version, 1)
        XCTAssertGreaterThan(fixture.rows.count, 498)
        XCTAssertEqual(Set(fixture.rows.map(\.id)).count, fixture.rows.count)
        XCTAssertEqual(COUNTRY_FORMATS.count, 249)
        XCTAssertEqual(Set(COUNTRY_FORMATS.keys), Set(COUNTRIES.map { $0.0 }))
        XCTAssertEqual(COUNTRY_FORMATS["GB"]?.0, "dmy")
        XCTAssertEqual(COUNTRY_FORMATS["GB"]?.1, "h24")
        XCTAssertEqual(COUNTRY_FORMATS["US"]?.0, "mdy")
        XCTAssertEqual(COUNTRY_FORMATS["US"]?.1, "h12")
        for (country, order, cycle) in [
            ("CN", "ymd", "h24"), ("BR", "dmy", "h24"),
            ("RU", "dmy", "h24"), ("MX", "dmy", "h12"),
            ("KR", "ymd", "h12"), ("TW", "ymd", "h12"),
            ("IR", "ymd", "h24"), ("SA", "dmy", "h12"),
        ] {
            XCTAssertEqual(COUNTRY_FORMATS[country]?.0, order, country)
            XCTAssertEqual(COUNTRY_FORMATS[country]?.1, cycle, country)
        }
        for country in ["KG", "PY"] {
            XCTAssertEqual(COUNTRY_FORMATS[country]?.0, "dmy", country)
        }
        for kind in ["date", "clock"] {
            let rows = fixture.rows.filter { $0.id.hasPrefix("country-\(kind)-") }
            XCTAssertEqual(rows.count, 249)
            XCTAssertEqual(Set(rows.compactMap { $0.preferences.country }), Set(COUNTRY_FORMATS.keys))
        }
        for row in fixture.rows {
            let runtimeCountry = row.runtime.locale == "en-US" ? "US" : "GB"
            let policy = try XCTUnwrap(COUNTRY_FORMATS[row.preferences.country ?? runtimeCountry] ?? COUNTRY_FORMATS["GB"])
            let order = row.preferences.date_style == "long" ? "dmy"
                : row.preferences.date_style.flatMap { ["dmy", "mdy", "ymd"].contains($0) ? $0 : nil } ?? policy.0
            let cycle = row.preferences.time_style.flatMap { ["h12", "h24"].contains($0) ? $0 : nil } ?? policy.1
            XCTAssertEqual(row.date_order, order, row.id)
            XCTAssertEqual(row.hour_cycle, cycle, row.id)
            XCTAssertNotNil(row.now.range(of: #"^2026-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$"#, options: .regularExpression), row.id)
        }
        XCTAssertEqual(fixture.rows.first { $0.id == "invalid-nonleap" }?.expected, "Date unavailable")
        XCTAssertEqual(fixture.rows.first { $0.id == "invalid-clock-suffix" }?.expected, "Time unavailable")
    }

    func testMeasurementEntryRefusalsUseSelectedUnits() {
        XCTAssertEqual("Choose a supported unit for Blood glucose: mmol/L, mg/dL. Your entry is still here.",measurementRefusalMessage(measurementEntryRefusal("blood_glucose",6,nil,"zzz")!))
        XCTAssertEqual("Enter Blood glucose between 5.40546 and 1081.092 mg/dL.",measurementRefusalMessage(measurementEntryRefusal("blood_glucose",1081.0920001,nil,"mg/dL")!))
        XCTAssertEqual("999 mg/dL is outside the usual entry range of 54.0546–360.364 mg/dL. Check the value and unit before saving.",unusualNote("blood_glucose",999,"mg/dL"))
        XCTAssertNil(measurementEntryRefusal("blood_glucose",1081.092,nil,"mg/dL"))
        XCTAssertNil(measurementEntryRefusal("blood_glucose",5.40546,nil,"mg/dL"))
        XCTAssertEqual("value2",measurementEntryRefusal("blood_pressure",16,40,"kPa")?.field)
    }
    // MEASUREMENT_UNIT_VECTORS_V1_BEGIN
    private let MEASUREMENT_UNIT_VECTORS_V1 = """
    [
      ["U01","blood_glucose",90.091,"mg/dL","mmol/L","value",null,5],
      ["U02","blood_glucose",180.182,"MG/DL","mmol/L","value",null,10],
      ["U03","blood_glucose",5,"mmol/L","mg/dL","value",null,90.091],
      ["U04","blood_glucose",5.40546,"mg/dL","mmol/L","value",null,0.3],
      ["U05","blood_glucose",1081.092,"mg/dL","mmol/L","value",null,60],
      ["U06","blood_glucose",6.2,"","mmol/L","value",null,6.2],
      ["U07","blood_glucose",6.2,null,"mmol/L","value",null,6.2],
      ["U08","blood_glucose",90.091," mg / dl ","mmol/L","value",null,5],
      ["U09","weight",1000,"g","kg","value",null,1],
      ["U10","weight",10,"lbs","kg","value",null,4.5359237],
      ["U11","weight",2,"Kilogrammes","kg","value",null,2],
      ["U12","height",1750,"mm","cm","value",null,175],
      ["U13","blood_pressure",16,"kPa","mmHg","value",null,120.00992],
      ["U14","screen_time",2,"hours","min","value",null,120],
      ["U15","active_calories",418.4,"kJ","kcal","value",null,100],
      ["U16","temperature",98.6,"deg F","°C","value",null,37],
      ["U17","temperature",25,"°C","°F","value",null,77],
      ["U18","temperature",5,"°C","°F","spread",null,9],
      ["U19","temperature",50,"°C","°F","total",2,154],
      ["U20","temperature",154,"°F","°C","total",2,50],
      ["U21","temperature",0,"°C","°F","total",0,0],
      ["U22","temperature",50,"°C","°F","total",null,null],
      ["U23","inr",1.2,"  ","","value",null,1.2],
      ["U24","cigarettes",4,"/day","/day","value",null,4],
      ["U25","alcohol_units",2,"drinks","units","value",null,null],
      ["U26","heart_rate",60,"/min","bpm","value",null,null],
      ["U27","respiratory_rate",12,"bpm","/min","value",null,null],
      ["U28","weight",5,"constructor","kg","value",null,null],
      ["U29","weight",5,"kg","cm","value",null,null],
      ["U30","weight",0,"zzz","kg","value",null,null],
      ["U31","other",-2,"cups","cups","value",null,-2],
      ["U32","other",2,"kg","lb","value",null,null]
    ]
    """
    // MEASUREMENT_UNIT_VECTORS_V1_END
    func testMeasurementRegistryVectors() throws {
        let rows = try JSONSerialization.jsonObject(with: Data(MEASUREMENT_UNIT_VECTORS_V1.utf8)) as! [[Any]]
        for r in rows {
            let result = convertMetricValueChecked(r[1] as! String, (r[2] as! NSNumber).doubleValue, r[3] as? String, r[4] as? String, r[5] as! String, (r[6] as? NSNumber)?.doubleValue)
            if let expected = r[7] as? NSNumber {
                guard case .ok(let value) = result else { XCTFail(r[0] as! String); continue }
                XCTAssertEqual(value,expected.doubleValue,accuracy:1e-12*max(1,abs(expected.doubleValue)))
            } else {
                guard case .unsupported = result else { XCTFail(r[0] as! String); continue }
            }
        }
    }

    // ↔ web chartAxis.test.ts / LabResultsCard.test.tsx ↔ Android TwinLogicTest.kt.
    func testLabChartTicksUseGermanDeviceSeparatorIndependentlyOfLabRounding() {
        XCTAssertEqual("62,5", chartTickText(62.5, locale: Locale(identifier: "de_DE")))
        XCTAssertEqual("62,5005", chartTickText(62.5005, locale: Locale(identifier: "de_DE")))
        XCTAssertEqual("1.234,567", chartTickText(1234.567, locale: Locale(identifier: "de_DE")))
        XCTAssertEqual("63", formatLabValue("hba1c", 62.5, "mmol/mol", locale: "de-DE"))
    }

    // ↔ web fileScan.test.ts ↔ Android TwinLogicTest.kt FileScanTwinTest (malware-scan file state)
    func testFileScanCopyIsFrozen() {
        XCTAssertEqual(SCAN_PENDING_LABEL, "Checking file…")
        XCTAssertEqual(
            SCAN_PENDING_HINT,
            "Every file is checked for viruses before it can be opened or shared. This usually takes a few seconds, or a minute or two if the checker was idle.")
        XCTAssertEqual(SCAN_BLOCKED_LABEL, "Removed")
        XCTAssertEqual(
            SCAN_BLOCKED_HINT,
            "This file didn't pass the security check, so it was removed. It was never shared.")
        XCTAssertEqual(SCAN_PENDING_ERROR, "This file is still being checked. It'll be ready in a minute or two.")
        XCTAssertEqual(SCAN_BLOCKED_ERROR, "This file was removed because it didn't pass the security check.")
        XCTAssertEqual(
            FILE_BLOCKED_NOTIFICATION,
            "A file didn't pass the security check and was removed. It was never shared.")
        XCTAssertEqual(FILE_BLOCKED_TITLE, "File removed")
        XCTAssertEqual(SHARE_WAIT_ERROR, "You can share this file once it's been checked.")
    }

    // TWIN: web fileScan.test.ts ↔ Android FileScanTwinTest.missingOriginal.
    func testMissingOriginalIsFinal() {
        XCTAssertEqual(FILE_UNAVAILABLE_LABEL, "Original not included")
        XCTAssertEqual(FILE_UNAVAILABLE_ERROR, "Original file was not included in the archive.")
        for status in ["pending", "blocked", "clean", "not_scanned", nil] as [String?] {
            XCTAssertEqual(scanStatusLabel(status, fileAvailable: false), "Original not included")
            XCTAssertFalse(isFileServable(status, fileAvailable: false))
        }
        XCTAssertEqual(scanStatusLabel("blocked", fileAvailable: true), "Removed")
        XCTAssertTrue(isFileServable("clean", fileAvailable: true))
        XCTAssertEqual(scanErrorMessage(410, "file_unavailable"), FILE_UNAVAILABLE_ERROR)
        XCTAssertNil(scanErrorMessage(409, "file_unavailable"))
    }

    func testFileScanLabelsServableErrorsAndPollCadence() {
        XCTAssertEqual(scanStatusLabel("pending"), "Checking file…")
        XCTAssertEqual(scanStatusLabel("blocked"), "Removed")
        XCTAssertNil(scanStatusLabel("clean"))
        XCTAssertNil(scanStatusLabel("not_scanned"))
        XCTAssertNil(scanStatusLabel(nil))
        XCTAssertTrue(isFileServable("clean"))
        XCTAssertTrue(isFileServable("not_scanned"))
        XCTAssertFalse(isFileServable("pending"))
        XCTAssertFalse(isFileServable("blocked"))
        XCTAssertFalse(isFileServable(nil))
        XCTAssertFalse(isFileServable("some_future_state"))
        XCTAssertEqual(scanErrorMessage(409, "file_scan_pending"), SCAN_PENDING_ERROR)
        XCTAssertEqual(scanErrorMessage(410, "file_blocked"), SCAN_BLOCKED_ERROR)
        XCTAssertNil(scanErrorMessage(409, "something_else"))
        XCTAssertNil(scanErrorMessage(404, "file_blocked"))
        XCTAssertEqual(scanPollDelayMs(0), 5000)
        XCTAssertEqual(scanPollDelayMs(119_999), 5000)
        XCTAssertEqual(scanPollDelayMs(120_000), 30000)
        XCTAssertEqual(scanPollDelayMs(599_999), 30000)
        XCTAssertNil(scanPollDelayMs(600_000))
    }

    func testPendingUploadsCapsAndEviction() {
        let mb = 1024 * 1024
        let cache = PendingUploads()
        XCTAssertTrue(cache.put("a", bytes: Data(count: 3), contentType: "image/png"))
        XCTAssertEqual(cache.get("a")?.bytes.count, 3)
        XCTAssertEqual(cache.get("a")?.contentType, "image/png")
        cache.evict("a")
        XCTAssertNil(cache.get("a"))
        XCTAssertFalse(cache.put("big", bytes: Data(count: 26 * mb), contentType: "application/pdf"))
        XCTAssertNil(cache.get("big"))
        for i in 0..<5 { cache.put("f\(i)", bytes: Data(count: 24 * mb), contentType: "application/pdf") }
        XCTAssertNil(cache.get("f0"))
        XCTAssertNotNil(cache.get("f1"))
        XCTAssertNotNil(cache.get("f4"))
        cache.clear()
        XCTAssertNil(cache.get("f4"))
    }

    // ↔ Android TwinLogicTest.kt ↔ web SharePasswordEmail.test.tsx
    func testSharePasswordsLeaveEmail() {
        XCTAssertEqual(SHARE_PASSWORD_EMAIL_NOTE, "The email does not include the password. Copy it now — it is shown only once. Give it to the recipient another way, such as a text or a call.")
        XCTAssertEqual(SCHEDULE_PASSWORD_NOTE, "Copy this password now — it is shown only once. Each future link from this schedule uses it. Emails do not include it; give it to the recipient another way, such as a text or a call. Already-sent links keep their previous password until they expire or you revoke them.")
    }

    func testRegimenClassErrorsRetainEveryExisting422DetailShape() throws {
        for wire in [#"{"detail":{"code":"regimen_class_invalid"}}"#,
                     #"{"detail":{"code":"regimen_dose_invalid","message":"Enter an amount and unit, or choose Dose not known."}}"#,
            #"{"detail":"a schedule warning"}"#,
            #"{"detail":[{"loc":["body","name"],"msg":"Field required","type":"missing"}]}"#] {
            let original = Data(wire.utf8)
            let decoded = try JSONDecoder().decode(RegimenClassInvalidResponse.self, from: original)
            let encoded = try JSONEncoder().encode(decoded)
            XCTAssertEqual(try JSONSerialization.jsonObject(with: original) as? NSDictionary,
                try JSONSerialization.jsonObject(with: encoded) as? NSDictionary)
        }
    }

    // ↔ Android TwinLogicTest.kt; backend test_regimen_creation_safety.py.
    func testRegimenDoseContractsKeepUnknownLegacyReadsAndPrecisePositiveWrites() throws {
        for pair in ["", #", "dose":null,"dose_unit":null"#, #", "dose":0,"dose_unit":"mg""#] {
            let wire = "{\"id\":\"regimen\",\"member_id\":\"person\",\"name\":\"Ramipril\"\(pair)}"
            let row = try JSONDecoder().decode(SupplementOut.self, from: Data(wire.utf8))
            if pair.contains("\"mg\"") { XCTAssertEqual(0, row.dose) }
            else {
                XCTAssertNil(row.dose)
                XCTAssertNil(row.dose_unit)
            }
        }
        let create = SupplementCreate(member_id: "person", name: "Ramipril", dose: 0.0001, dose_unit: "mg")
        let wire = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(create)) as? [String: Any])
        XCTAssertEqual(0.0001, wire["dose"] as? Double)
        XCTAssertEqual("mg", wire["dose_unit"] as? String)
        // A create that never asked "Keep private" (travel prophylaxis) omits it, as
        // web does; the server applies the unit's default to an omitted flag
        // (private_egress.creation_private). An explicit choice is sent.
        // TWIN: Android TravelWriteRetryTest.prophylaxisAddOmitsTheUnaskedPrivacyFlagLikeWeb.
        XCTAssertNil(wire["exclude_from_processing"])
        let chosen = SupplementCreate(member_id: "person", name: "Ramipril", exclude_from_processing: true)
        let chosenWire = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(chosen)) as? [String: Any])
        XCTAssertEqual(true, chosenWire["exclude_from_processing"] as? Bool)
        let detail = try JSONDecoder().decode(RegimenDoseInvalidDetail.self, from: Data(
            #"{"code":"regimen_dose_invalid","message":"Enter an amount and unit, or choose Dose not known."}"#.utf8
        ))
        XCTAssertEqual("regimen_dose_invalid", detail.code)
        XCTAssertEqual("Enter an amount and unit, or choose Dose not known.", detail.message)
    }

    // ↔ Android TwinLogicTest.kt; backend duplicate/replay contract.
    func testRegimenDuplicateContractsRetainCandidateContextAndRequestPreconditions() throws {
        let wire = #"{"code":"regimen_duplicate_review_changed","message":"Review again","member_id":"person","kind":"medication","candidates":[{"id":"item","member_id":"person","kind":"medication","name":"Ramipril","dose":null,"dose_unit":null,"is_course":true,"started_on":"2026-09-07","ended_on":"2026-09-08"}],"review_version":"opaque"}"#
        let detail = try JSONDecoder().decode(RegimenDuplicateReviewDetail.self, from: Data(wire.utf8))
        XCTAssertEqual("person", detail.member_id)
        XCTAssertEqual("item", detail.candidates.first?.id)
        XCTAssertNil(detail.candidates.first?.dose)
        XCTAssertEqual("opaque", detail.review_version)
        let create = SupplementCreate(member_id: "person", name: "Ramipril", confirm_duplicate: true, review_version: "opaque")
        let createWire = try JSONSerialization.jsonObject(with: JSONEncoder().encode(create)) as! [String: Any]
        XCTAssertEqual(true, createWire["confirm_duplicate"] as? Bool)
        let patch = SupplementUpdate(active: true, confirm_duplicate: true, review_version: "opaque")
        let patchWire = try JSONSerialization.jsonObject(with: JSONEncoder().encode(patch)) as! [String: Any]
        XCTAssertEqual("opaque", patchWire["review_version"] as? String)
        // Negative control: an untouched draft carries no confirmation at all (not `false`), so an
        // Inbox medication change that edits nothing stays {} ("Nothing to change").
        let plainCreate = try JSONSerialization.jsonObject(with: JSONEncoder().encode(SupplementCreate(member_id: "person", name: "Ramipril"))) as! [String: Any]
        XCTAssertNil(plainCreate["confirm_duplicate"])
        let plainPatch = try JSONSerialization.jsonObject(with: JSONEncoder().encode(SupplementUpdate(active: true))) as! [String: Any]
        XCTAssertNil(plainPatch["confirm_duplicate"])
        let automated = try JSONDecoder().decode(RegimenDuplicateReviewDetail.self, from: Data(#"{"code":"regimen_duplicate_review_required","message":"Review","member_id":"person","kind":"medication","candidates":[],"review_version":null}"#.utf8))
        XCTAssertTrue(automated.candidates.isEmpty)
        XCTAssertNil(automated.review_version)
    }

    // ↔ web supplements.test.ts ↔ Android TwinLogicTest.kt
    func testRemoveDoseLabelIdentifiesLoggedTimeOrFallsBackToEarlier() {
        XCTAssertEqual(removeDoseLabel("08:10"), "Remove dose logged 08:10")
        XCTAssertEqual(removeDoseLabel("09:45"), "Remove dose logged 09:45")
        XCTAssertEqual(removeDoseLabel("logged"), "Remove dose logged earlier")
    }

    private let eps = 1e-9

    // ↔ web supplements.test.ts ↔ Android TwinLogicTest.kt
    func testDoseChipAppendsRecordedDose() {
        XCTAssertEqual(doseChipLabel("08:10", "1000 IU (half dose)"), "08:10 · 1000 IU (half dose)")
    }
    func testDoseChipLeavesUsualDoseAlone() {
        XCTAssertEqual(doseChipLabel("08:10", nil), "08:10")
        XCTAssertEqual(doseChipLabel("logged", "  "), "logged")
    }
    func testDoseChipTrimsRecordedDose() {
        XCTAssertEqual(doseChipLabel("08:10", " 500 mg "), "08:10 · 500 mg")
    }



    // TWIN: web schedule/glucoseSummary tests, Android TwinLogicTest, Python measurement_policy.py.
    func testSummaryPolicyReferenceAndConsensusVectors() throws {
        struct Reference: Decodable { let metric: String; let unit: String?; let range: [Double]? }
        struct Cumulative: Decodable { let name: String?; let expected: Bool }
        struct Consensus: Decodable {
            let unit: String; let edges: [Double]; let keys: [String]
            let lo_inclusive: [Bool]; let hi_inclusive: [Bool]; let values: [Double]; let indices: [Int]
        }
        struct Fixture: Decodable { let general_references: [Reference]; let custom_cumulative: [Cumulative]; let consensus: [Consensus] }
        let url = try XCTUnwrap(Bundle(for: type(of: self)).url(forResource: "measurement_summary_policy_v1", withExtension: "json"))
        let fixture = try JSONDecoder().decode(Fixture.self, from: Data(contentsOf: url))
        for v in fixture.general_references {
            let actual = metricNormalRange(v.metric, v.unit)
            if let expected = v.range {
                XCTAssertEqual(try XCTUnwrap(actual).0, expected[0], accuracy: 1e-8)
                XCTAssertEqual(try XCTUnwrap(actual).1, expected[1], accuracy: 1e-8)
            } else { XCTAssertNil(actual) }
        }
        for v in fixture.custom_cumulative { XCTAssertEqual(isCumulativeMetric("other", v.name), v.expected) }
        for v in fixture.consensus {
            let bands = try XCTUnwrap(glucoseConsensusBands(v.unit))
            XCTAssertEqual(bands.dropLast().compactMap { $0.hi }, v.edges)
            XCTAssertEqual(bands.map { $0.key }, v.keys)
            XCTAssertEqual(bands.map { $0.lo_inclusive }, v.lo_inclusive)
            XCTAssertEqual(bands.map { $0.hi_inclusive }, v.hi_inclusive)
            XCTAssertTrue(bands.allSatisfy { $0.unit == v.unit })
            for (value, expected) in zip(v.values, v.indices) {
                let index = bands.firstIndex { b in
                    (b.lo == nil || value > b.lo! || (b.lo_inclusive && value == b.lo!)) &&
                        (b.hi == nil || value < b.hi! || (b.hi_inclusive && value == b.hi!))
                }
                XCTAssertEqual(index, expected)
            }
        }
        XCTAssertEqual(glucoseConsensusBands("mg/dL"), glucoseConsensusBands("mg / dl"))
        XCTAssertNil(glucoseConsensusBands("cups"))
    }

    func testEffectiveRangeProjectsTheDeliveredRangeAndNeverResolvesLocally() throws {
        // (twin: web schedule.test.ts "effectiveRange (display projection …)", Android TwinLogicTest).
        let glucose = testDelivered("mmol/L", 3.9, 10, label: "Condition-based target")
        XCTAssertNil(effectiveRange(nil, "blood_glucose", "mg/dL"))
        XCTAssertEqual(effectiveRange(glucose, "blood_glucose", "mmol/L"), glucose)
        XCTAssertEqual(effectiveRange(glucose, "blood_glucose", nil), glucose)
        let shown = try XCTUnwrap(effectiveRange(glucose, "blood_glucose", "mg/dL"))
        XCTAssertEqual(shown.unit, "mg/dL")
        XCTAssertEqual(try XCTUnwrap(shown.low), 70.27098, accuracy: 1e-5)
        XCTAssertEqual(try XCTUnwrap(shown.high), 180.182, accuracy: 1e-5)
        XCTAssertEqual(shown.states, glucose.states)
        XCTAssertEqual(shown.label, "Condition-based target")
        XCTAssertNil(effectiveRange(glucose, "blood_glucose", "cups"))
        var broken = glucose
        broken.states.high = "unavailable"
        XCTAssertEqual(drawableBand(broken), DrawableBand(low: 3.9))
        XCTAssertEqual(drawableBand(nil), DrawableBand())
    }

    // --- metricNormalRange (web twin: schedule.ts) ----------------------------------------

    // Twin vectors: web schedule.test.ts "reads a null/blank glucose unit as the mmol/L
    // canonical…" ↔ Android `null_unit_glucose_is_the_mmol_canonical`.
    func testNullUnitGlucoseIsTheMmolCanonical() {
        XCTAssertEqual(3.9, metricNormalRange("blood_glucose", nil)?.0)
        XCTAssertEqual(7.8, metricNormalRange("blood_glucose", nil)?.1)
        XCTAssertEqual(3.9, metricNormalRange("blood_glucose", "  ")?.0)
        XCTAssertEqual(3.9, metricNormalRange("blood_glucose", "MMOL/L")?.0)
        XCTAssertEqual(70.27098, metricNormalRange("blood_glucose", "mg/dl")?.0)
        XCTAssertEqual(140.54196, metricNormalRange("blood_glucose", "mg/dl")?.1)
        XCTAssertNil(metricNormalRange("blood_glucose", "furlongs"))
    }

    func testReferenceRangesAreUnitAware() {
        XCTAssertEqual(90.0, metricNormalRange("blood_pressure", nil)?.0)
        XCTAssertEqual(120.0, metricNormalRange("blood_pressure", nil)?.1)
        XCTAssertEqual(60.0, metricNormalRange("heart_rate", "bpm")?.0)
        XCTAssertEqual(100.0, metricNormalRange("heart_rate", "bpm")?.1)
        XCTAssertEqual(3.9, metricNormalRange("blood_glucose", "mmol/L")?.0)
        XCTAssertEqual(7.8, metricNormalRange("blood_glucose", "mmol/L")?.1)
        XCTAssertEqual(70.27098, metricNormalRange("blood_glucose", "mg/dL")?.0)
        XCTAssertEqual(140.54196, metricNormalRange("blood_glucose", "mg/dL")?.1)
        XCTAssertEqual(96.98, metricNormalRange("temperature", "°F")!.0,accuracy:1e-12)
        XCTAssertEqual(98.96, metricNormalRange("temperature", "°F")!.1,accuracy:1e-12)
        XCTAssertEqual(36.1, metricNormalRange("temperature", "°C")?.0)
        XCTAssertEqual(37.2, metricNormalRange("temperature", "°C")?.1)
        XCTAssertNil(metricNormalRange("something_custom", nil))
    }

    // --- diastolic band + effectiveRange (twin: web schedule.ts, Android TwinLogicTest.kt) ---------
    // 2. metricNormalRange returns the SYSTOLIC band for blood pressure, so a paired chart needs
    // a second band or the diastolic series is judged against the systolic one.

    func testMetricNormalRange2IsTheDiastolicBandForBloodPressureOnly() {
        XCTAssertEqual(60.0, metricNormalRange2("blood_pressure", "mmHg")?.0)
        XCTAssertEqual(80.0, metricNormalRange2("blood_pressure", "mmHg")?.1)
        XCTAssertNil(metricNormalRange2("heart_rate", "bpm"))
        XCTAssertNil(metricNormalRange2("weight", "kg"))
    }




    // The three lockstep cases below are pinned identically in web schedule.test.ts and Android
    // TwinLogicTest.kt.


    func testADeliveredPersonalDiastolicBandDrivesTheVerdict() {
        let own = testDelivered("mmHg", 100, 130, 65, 85, label: "Personal target")
        // The general 60–80 band would call 120/83 high.
        XCTAssertEqual("normal", bpBandStatus(120, 83, own))
        XCTAssertEqual("low", bpBandStatus(120, 62, own))
    }

    // --- the paired chart's second band + captions (twin: web MeasurementChart `band2` memo and
    // legend, Android TwinLogicTest.kt chartBand2 / bandCaptions) ------------------------------

    func testTheDiastolicChartBandFollowsTheWebRules() {
        // No built-in default — only the caller's (delivered) band.
        XCTAssertNil(chartBand2("blood_pressure", "mmHg", nil, nil, (90, 120), false))
        let own = chartBand2("blood_pressure", "mmHg", 65, 85, (100, 130), false)
        XCTAssertEqual(65.0, own?.0)
        XCTAssertEqual(85.0, own?.1)
        // No systolic band means no diastolic band; a cumulative chart has neither.
        XCTAssertNil(chartBand2("blood_pressure", "mmHg", 65, 85, nil, false))
        XCTAssertNil(chartBand2("blood_pressure", "mmHg", 60, 80, (90, 120), true))
        // The drawableBand hand-off the person card and Measurements screen make.
        let e = drawableBand(testDelivered("mmHg", 90, 120, 60, 80))
        let handOff = chartBand2("blood_pressure", "mmHg", e.value2Low, e.value2High, (e.low!, e.high!), false)
        XCTAssertEqual(60.0, handOff?.0)
        XCTAssertEqual(80.0, handOff?.1)
    }

    func testPairedChartCaptionsNameEachSeries() {
        XCTAssertEqual(
            ["typical range (systolic) 90–120 mmHg", "typical range (diastolic) 60–80 mmHg"],
            bandCaptions("typical range", (90, 120), (60, 80), true, " mmHg")
        )
        XCTAssertEqual(
            ["typical range 90–120 mmHg"],
            bandCaptions("typical range", (90, 120), (60, 80), false, " mmHg")
        )
        XCTAssertEqual(["your range 100–130 mmHg"], bandCaptions("your range", (100, 130), nil, true, " mmHg"))
        XCTAssertEqual(["typical range 5.5–7"], bandCaptions("typical range", (5.5, 7), nil, false, ""))
        XCTAssertEqual([String](), bandCaptions("typical range", nil, nil, false, " mmHg"))
    }

    // TWIN: web/src/lib/parseNumber.test.ts ↔ Android TwinLogicTest.kt.
    private let PARSE_NUMBER_VECTORS_V1 = #"""
[
  ["6,2", 6.2],
  ["6.2", 6.2],
  [" -0,5 ", -0.5],
  [".5", 0.5],
  [",5", 0.5],
  ["5.", 5],
  ["5,", 5],
  ["1,234", 1.234],
  ["+6,2", 6.2],
  ["+.5", 0.5],
  ["-,5", -0.5],
  ["0", 0],
  ["0006,20", 6.2],
  ["\t\n6,2\r ", 6.2],
  ["\u00a06,2\u202f", 6.2],
  ["\ufeff6,2\ufeff", 6.2],
  ["1.234,5", null],
  ["1,234.5", null],
  ["1 000", null],
  ["1\u00a0000", null],
  ["1\u202f000", null],
  ["1'000", null],
  ["6\t2", null],
  ["6\n2", null],
  ["1e3", null],
  ["1E3", null],
  ["1e-3", null],
  ["0x10", null],
  ["0x1p3", null],
  ["1d", null],
  ["1f", null],
  ["inf", null],
  ["nan", null],
  ["0b10", null],
  ["NaN", null],
  ["Infinity", null],
  ["-Infinity", null],
  ["+", null],
  ["-", null],
  [",", null],
  [".", null],
  ["+.", null],
  ["-,", null],
  ["", null],
  ["   ", null],
  ["6,,2", null],
  ["6..2", null],
  ["6,2,", null],
  ["++6", null],
  ["+ 6", null],
  ["6kg", null],
  ["６", null],
  ["٦", null],
  ["−6", null],
  ["6\u200b", null],
  ["9999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999", null]
]
"""#

    // ↔ web/src/lib/parseNumber.test.ts ↔ Android TwinLogicTest.kt.
    private let FORMAT_DECIMAL_INPUT_VECTORS_V1 = #"""
[
  "0.0001",
  "1e-7",
  "123456789012345680000",
  "75.5",
  "-0.5",
  "0",
  "-0",
  "5e-324",
  "1.7976931348623157e308",
  "-1.7976931348623157e308"
]
"""#

    func testDecimalInputPrefillsRoundTripLosslessly() throws {
        let rows = try XCTUnwrap(JSONSerialization.jsonObject(
            with: Data(FORMAT_DECIMAL_INPUT_VECTORS_V1.utf8)) as? [String])
        for raw in rows {
            let value = try XCTUnwrap(Double(raw))
            let text = formatDecimalInput(value)
            XCTAssertNotNil(text.range(of: #"^-?[0-9]+(?:\.[0-9]+)?\z"#, options: .regularExpression), raw)
            XCTAssertEqual(try XCTUnwrap(parseNumber(text)).bitPattern, value.bitPattern, raw)
        }
        XCTAssertEqual(formatDecimalInput(75.5), "75.5")
        XCTAssertEqual(formatDecimalInput(70), "70")
        XCTAssertEqual(formatDecimalInput(70, keepDecimalZero: true), "70.0")
        XCTAssertEqual(formatDecimalInput(-0.0), "-0")
        XCTAssertEqual(formatDecimalInput(1e-7), "0.0000001")
        XCTAssertEqual(formatDecimalInput(1.2345678901234568e20), "123456789012345680000")
    }

    func testParseNumberVectorsV1AndHintMatchAllClients() throws {
        let rows = try XCTUnwrap(JSONSerialization.jsonObject(
            with: Data(PARSE_NUMBER_VECTORS_V1.utf8)) as? [[Any]])
        for row in rows {
            let raw = try XCTUnwrap(row[0] as? String)
            let actual = parseNumber(raw)
            if row[1] is NSNull { XCTAssertNil(actual, raw) }
            else {
                let expected = try XCTUnwrap(row[1] as? NSNumber)
                XCTAssertEqual(try XCTUnwrap(actual, raw), expected.doubleValue, raw)
            }
        }
        XCTAssertEqual(DECIMAL_HINT, "Use a dot or comma for decimals. Don't use thousands separators.")
    }

    // ↔ web measurementBounds.test.ts ↔ Android TwinLogicTest.kt; reuse the parseNumber literal vectors.
    func testMeasurementBoundsCallersUseParseNumberVectorsV1() throws {
        let rows = try XCTUnwrap(JSONSerialization.jsonObject(
            with: Data(PARSE_NUMBER_VECTORS_V1.utf8)) as? [[Any]])
        for row in rows {
            let raw = try XCTUnwrap(row[0] as? String)
            let expected = (row[1] as? NSNumber)?.doubleValue
            let allowed = expected.map { $0 >= 0 } ?? (!raw.contains("-") && !raw.contains("−"))
            XCTAssertEqual(measurementValueAllowed("weight", raw), allowed, raw)
            XCTAssertTrue(measurementValueAllowed("other", raw), raw)
            let error = measurementDraftError("other", raw, nil, "widgets")
            XCTAssertEqual(error?.field, expected == nil ? "value" : nil, raw)
            XCTAssertEqual(error?.message, expected == nil ? DECIMAL_HINT : nil, raw)
            let decimalError = expected == nil && !raw.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? DECIMAL_HINT : nil
            let inverted = expected.map { $0 > 5 } ?? false
            XCTAssertEqual(rangeFieldError(raw), decimalError, raw)
            XCTAssertEqual(rangeBandError(false, raw, "5", "", ""),
                decimalError ?? (inverted ? "The low value must be less than the high value." : nil), raw)
            XCTAssertEqual(rangeBandError(true, "", "", raw, "5"),
                decimalError ?? (inverted ? "Diastolic low must be less than diastolic high." : nil), raw)
            XCTAssertEqual(rangeBandError(false, "", raw, "", ""), decimalError, raw)
            XCTAssertEqual(rangeBandError(true, "", "", "", raw), decimalError, raw)
            XCTAssertEqual(rangeBandError(false, "", "", "", "", raw), decimalError, raw)
            XCTAssertNil(rangeBandError(false, "", "", raw, raw), raw)
        }
    }

    func testRangeDraftsAllowBlanksAndRefuseInvalidTextBeforeInversion() {
        for raw in ["", "   ", "\t\n", "\u{00a0}\u{202f}", "\u{feff}"] {
            XCTAssertNil(rangeFieldError(raw), raw)
            XCTAssertNil(rangeBandError(true, raw, raw, raw, raw, raw), raw)
        }
        XCTAssertEqual(DECIMAL_HINT, rangeBandError(true, "130", "90", "1e3", "80"))
        XCTAssertEqual(DECIMAL_HINT, rangeBandError(false, "130", "90", "", "", "abc"))
    }

    func testStrictDecimalCallersKeepCommaValuesAndRejectExponents() throws {
        XCTAssertEqual(DECIMAL_HINT, rangeBandError(false, "1e3", "5", "", ""))
        XCTAssertEqual(DECIMAL_HINT, rangeBandError(false, "Infinity", "5", "", ""))
        XCTAssertEqual("The low value must be less than the high value.", rangeBandError(false, "6,2", "5.", "", ""))
        let body = rangeUpsert("m1", "blood_glucose", nil, "mmol/L", "", "6,2", "5.", "", "")
        XCTAssertNil(body.low)
        XCTAssertEqual(try XCTUnwrap(body.high), 6.2)
        XCTAssertEqual(try XCTUnwrap(body.target), 5)
        XCTAssertNil(parseAmount("1e3"))
        XCTAssertEqual(parseAmount("6,2"), 6.2)
    }

    // --- rangeBandError (twin: Android ui/Metrics.kt; web lib/measurementBounds.ts) --

    func testRangeBandErrorNamesTheInvertedHalf() {
        XCTAssertEqual(
            "The low value must be less than the high value.",
            rangeBandError(false, "130", "90", "", "")
        )
        XCTAssertEqual(
            "Systolic low must be less than systolic high.",
            rangeBandError(true, "130", "90", "", "")
        )
        XCTAssertEqual(
            "Diastolic low must be less than diastolic high.",
            rangeBandError(true, "90", "130", "90", "60")
        )
        XCTAssertNil(rangeBandError(true, "90", "120", "60", "80"))
        // Equal is allowed — the server rejects only low > high.
        XCTAssertNil(rangeBandError(true, "90", "90", "70", "70"))
        // An unpaired band ignores the diastolic fields.
        XCTAssertNil(rangeBandError(false, "90", "130", "90", "60"))
        // Blank is unset; non-numeric text must never clear a saved bound.
        XCTAssertNil(rangeBandError(false, "", "120", "", ""))
        XCTAssertEqual(DECIMAL_HINT, rangeBandError(false, "abc", "5", "", ""))
        // A comma decimal (a German keyboard) is a number, as the editor saves it (`parseNumber`)
        // — Android read it as blank until it shared this rule.
        XCTAssertEqual(
            "Systolic low must be less than systolic high.",
            rangeBandError(true, "90,5", "90", "", "")
        )
        XCTAssertEqual(
            "Systolic low must be less than systolic high.",
            rangeBandError(true, "95,5", "80", "", "")
        )
        XCTAssertEqual(
            "Diastolic low must be less than diastolic high.",
            rangeBandError(true, "90", "120", "80,5", "60")
        )
        XCTAssertNil(rangeBandError(false, "4,5", "7,8", "", ""))
    }

    // --- the range editor's prefill + PUT body (twin: Android TwinLogicTest.kt; web
    //     EditRangeDialog sync/save) -------------------------------------------------------------

    func testTheRangeEditorOpensOnTheOverrideThenTheBuiltinBand() {
        // A diastolic band set on another client opens as itself — prefilled 60/80 instead, a save
        // would overwrite it with the default.
        XCTAssertEqual("65", rangeFieldPrefill(65, "mmHg", "mmHg", 60, "blood_pressure"))
        XCTAssertEqual("60", rangeFieldPrefill(nil, nil, "mmHg", 60, "blood_pressure"))
        // An override saved in another unit opens converted into the unit shown.
        XCTAssertEqual("90.09", rangeFieldPrefill(5, "mmol/L", "mg/dL", 70, "blood_glucose"))
        XCTAssertEqual("5.5", rangeFieldPrefill(nil, nil, "mmol/L", 5.5, "blood_glucose"))
        XCTAssertEqual("", rangeFieldPrefill(nil, nil, "kg", nil, "weight"))
    }

    func testABloodPressureRangeSaveCarriesItsDiastolicBand() {
        // Regression (R-RANGE): the PUT REPLACES the stored row, and the mobile editors sent no
        // value2 — saving any BP range on Android/iOS wiped a diastolic band set on web.
        XCTAssertEqual(
            MetricRangeUpsert(
                member_id: "m1", metric_type: "blood_pressure", unit: "mmHg",
                low: 100, high: 130, value2_low: 65, value2_high: 85
            ),
            rangeUpsert("m1", "blood_pressure", nil, "mmHg", "100", "130", "", "65", "85")
        )
        // A cleared diastolic pair is sent as cleared (web parity: the fields are the band).
        XCTAssertEqual(
            MetricRangeUpsert(member_id: "m1", metric_type: "blood_pressure", unit: "mmHg", low: 100, high: 130),
            rangeUpsert("m1", "blood_pressure", nil, "mmHg", "100", "130", "", "", "")
        )
        // An unpaired metric never sends a second band, whatever the (hidden) fields hold.
        XCTAssertEqual(
            MetricRangeUpsert(member_id: "m1", metric_type: "weight", unit: "kg", low: 60, high: 80, target: 72.5),
            rangeUpsert("m1", "weight", nil, "kg", "60", "80", "72.5", "65", "85")
        )
        // A custom series keeps its name; a standard metric never carries one.
        XCTAssertEqual(
            MetricRangeUpsert(member_id: "m1", metric_type: "other", custom_metric: "mood", low: 3, high: 5),
            rangeUpsert("m1", "other", "mood", nil, "3", "5", "", "", "")
        )
        XCTAssertNil(rangeUpsert("m1", "weight", "stray", "kg", "", "", "", "", "").custom_metric)
        // A comma decimal is saved as the number it is — Android sent it as null, which
        // the PUT's replace semantics turned into a wiped (or silently unsaved) band.
        XCTAssertEqual(
            MetricRangeUpsert(member_id: "m1", metric_type: "blood_glucose", unit: "mmol/L", low: 4.5, high: 7.8),
            rangeUpsert("m1", "blood_glucose", nil, "mmol/L", "4,5", "7,8", "", "", "")
        )
        XCTAssertEqual(
            MetricRangeUpsert(
                member_id: "m1", metric_type: "blood_pressure", unit: "mmHg",
                low: 95.5, high: 120, target: 110.5, value2_low: 60.5, value2_high: 80
            ),
            rangeUpsert("m1", "blood_pressure", nil, "mmHg", "95,5", "120", "110,5", "60,5", "80")
        )
    }

    // --- user-owned reference ranges ------

    func testTheRangeCopyIsTheFrozenWording() {
        XCTAssertEqual("Choose a range", RangeCopy.CHOOSE_RANGE)
        XCTAssertEqual("Use suggested range", RangeCopy.USE_SUGGESTED)
        XCTAssertEqual("Remove my range", RangeCopy.REMOVE_RANGE)
        XCTAssertEqual("General adult reference", RangeCopy.SOURCE_GENERAL)
        XCTAssertEqual("Based on a condition in this person's record", RangeCopy.SOURCE_CONDITION)
        XCTAssertEqual("Leave a field blank for no limit on that side.", RangeCopy.FIELD_BLANK_NOTE)
        XCTAssertEqual("Within your range", RangeCopy.WITHIN)
        XCTAssertEqual("Above your range", RangeCopy.ABOVE)
        XCTAssertEqual("Below your range", RangeCopy.BELOW)
        XCTAssertEqual(
            "Suggested: 90–120/60–80 mmHg — General adult reference. This is general information, " +
                "not medical advice. Use the range your clinician gave you if you have one.",
            RangeCopy.suggestionNote("90–120/60–80", "mmHg", RangeCopy.SOURCE_GENERAL)
        )
        XCTAssertEqual(
            "Suggested: 1–5 — General adult reference. This is general information, " +
                "not medical advice. Use the range your clinician gave you if you have one.",
            RangeCopy.suggestionNote("1–5", nil, RangeCopy.SOURCE_GENERAL)
        )
    }

    // The log dialog's range offer. TWIN: shared vectors
    // tests/fixtures/lab_reference_ranges_v1.json (`offers_range_choice`, `copy.no_range_yet`) ↔ web
    // ranges.test.ts ↔ Android TwinLogicTest.
    func testTheLogDialogRangeOfferFollowsTheSharedVectors() throws {
        let url = try XCTUnwrap(Bundle(for: TwinLogicTests.self).url(forResource: "lab_reference_ranges_v1", withExtension: "json"))
        let fixture = try XCTUnwrap(try JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
        let copy = try XCTUnwrap(fixture["copy"] as? [String: String])
        XCTAssertEqual(copy["no_range_yet"], RangeCopy.NO_RANGE_YET)
        let rows = try XCTUnwrap(fixture["offers_range_choice"] as? [[String: Any]])
        XCTAssertEqual(rows.count, 6)
        for row in rows {
            let name = try XCTUnwrap(row["name"] as? String)
            // NSNull stands for JSON null: no resolved range at all.
            var resolved: ResolvedRangeOut? = nil
            if let r = row["resolved"] as? [String: Any] {
                func edge(_ key: String) -> Double? { (r[key] as? NSNumber)?.doubleValue }
                resolved = testDelivered(nil, edge("low"), edge("high"), edge("value2_low"), edge("value2_high"), target: edge("target"))
            }
            XCTAssertEqual(
                offersRangeChoice(delivered: try XCTUnwrap(row["delivered"] as? Bool), resolved: resolved),
                try XCTUnwrap(row["expected"] as? Bool),
                name
            )
        }
    }

    func testAVerdictIsWordedAsYourRangeNeverNormal() {
        XCTAssertEqual("Below your range", rangeVerdictText("low"))
        XCTAssertEqual("Above your range", rangeVerdictText("high"))
        XCTAssertEqual("Within your range", rangeVerdictText("normal"))
        // A row's status word is the same for blood pressure and every other metric.
        XCTAssertEqual("Within your range", measurementRowStatus("blood_pressure", "Within your range · 90–120/60–80"))
        XCTAssertEqual("Above your range", measurementRowStatus("heart_rate", "Above your range · 60–100"))
    }

    func testTheSuggestionOffersOnlyWhatTheServerDelivered() {
        let general = testDelivered("mmHg", 90, 120, 60, 80, label: "General reference", source: "general")
        XCTAssertTrue(hasRangeSuggestion(general, "blood_pressure", "mmHg"))
        XCTAssertFalse(hasRangeSuggestion(nil, "blood_pressure", "mmHg"))
        // Every component absent (the person set them all): nothing to choose.
        XCTAssertFalse(hasRangeSuggestion(testDelivered("mmHg", nil, nil), "blood_pressure", "mmHg"))
        XCTAssertEqual("Choose a range", rangeActionLabel(general, "blood_pressure", "mmHg"))
        XCTAssertEqual("Edit range", rangeActionLabel(nil, "blood_pressure", "mmHg"))
        XCTAssertEqual("Choose a range for Heart rate", rangeActionAccessibilityLabel("Choose a range", "Heart rate"))
        XCTAssertEqual(
            "Suggested: 90–120/60–80 mmHg — General adult reference. This is general information, " +
                "not medical advice. Use the range your clinician gave you if you have one.",
            suggestionNoteText(general, "blood_pressure", "mmHg")
        )
        let condition = testDelivered("mmol/L", 4, 7, label: "Condition-based target")
        XCTAssertEqual(
            "Suggested: 4–7 mmol/L — Based on a condition in this person's record. This is general information, " +
                "not medical advice. Use the range your clinician gave you if you have one.",
            suggestionNoteText(condition, "blood_glucose", "mmol/L")
        )
        // A label this build does not know still reads as the general adult reference.
        XCTAssertEqual(
            "Suggested: 90–120 mmHg — General adult reference. This is general information, " +
                "not medical advice. Use the range your clinician gave you if you have one.",
            suggestionNoteText(testDelivered("mmHg", 90, 120, label: "Something new"), "blood_pressure", "mmHg")
        )
        XCTAssertNil(suggestionNoteText(nil, "blood_pressure", "mmHg"))
    }

    func testTheEditorOpensOnTheSuggestionAndOnlyWithoutASummaryOnTheBuiltInBand() {
        let general = testDelivered("mmHg", 90, 120, 60, 80, label: "General reference", source: "general")
        XCTAssertEqual(
            RangeFallback(low: 90, high: 120, value2Low: 60, value2High: 80),
            rangeEditorFallback(general, "blood_pressure", "mmHg", summaryDelivered: true, hasPersonalBounds: false)
        )
        // Delivered in mmol/L, shown in mg/dL: the suggestion opens converted into the unit shown.
        let glucose = rangeEditorFallback(
            testDelivered("mmol/L", 3.9, 7.8, label: "General reference", source: "general"),
            "blood_glucose", "mg/dL", summaryDelivered: true, hasPersonalBounds: false
        )
        XCTAssertEqual(70.27, glucose.low ?? 0, accuracy: 0.01)
        XCTAssertEqual(140.54, glucose.high ?? 0, accuracy: 0.01)
        // NO summary delivered (offline / older server): the built-in default, never an empty editor.
        XCTAssertEqual(
            RangeFallback(low: 60, high: 100),
            rangeEditorFallback(nil, "heart_rate", "bpm", summaryDelivered: false, hasPersonalBounds: false)
        )
        // A READY summary that delivered no suggestion (resting heart rate, temperature, INR…) pre-fills nothing.
        XCTAssertEqual(
            RangeFallback(),
            rangeEditorFallback(nil, "heart_rate", "bpm", summaryDelivered: true, hasPersonalBounds: false)
        )
        // A delivered suggestion that offers nothing (the person set every side) is not overridden by the built-in.
        XCTAssertEqual(
            RangeFallback(),
            rangeEditorFallback(testDelivered("bpm", nil, nil), "heart_rate", "bpm", summaryDelivered: true, hasPersonalBounds: false)
        )
    }

    func testAPersonWithAnyBoundOpensTheirBlankSidesBlank() {
        // Rule 4: the suggestion / built-in band pre-fills only when the person has NO bound of their own.
        let general = testDelivered("mmHg", 90, 120, 60, 80, label: "General reference", source: "general")
        XCTAssertEqual(
            RangeFallback(),
            rangeEditorFallback(general, "blood_pressure", "mmHg", summaryDelivered: true, hasPersonalBounds: true)
        )
        XCTAssertEqual(
            RangeFallback(),
            rangeEditorFallback(nil, "heart_rate", "bpm", summaryDelivered: false, hasPersonalBounds: true)
        )
        // Composed with the field helper: a saved low 65 opens as 65, the blank high stays blank.
        let fallback = rangeEditorFallback(general, "blood_pressure", "mmHg", summaryDelivered: true, hasPersonalBounds: true)
        XCTAssertEqual("65", rangeFieldPrefill(65, "mmHg", "mmHg", fallback.low, "blood_pressure"))
        XCTAssertEqual("", rangeFieldPrefill(nil, nil, "mmHg", fallback.high, "blood_pressure"))
        // A favourite-only row carries no bound; a stored target or any side counts as one.
        var starOnly = MetricRangeOut(id: "r", member_id: "m1", metric_type: "weight", unit: "kg")
        starOnly.favorite = true
        XCTAssertFalse(hasPersonalBounds(nil))
        XCTAssertFalse(hasPersonalBounds(starOnly))
        XCTAssertTrue(hasPersonalBounds(MetricRangeOut(id: "r", member_id: "m1", metric_type: "weight", unit: "kg", low: 60)))
        XCTAssertTrue(hasPersonalBounds(MetricRangeOut(id: "r", member_id: "m1", metric_type: "weight", unit: "kg", target: 70)))
    }

    func testTheEditorNoteFollowsWhatTheFieldsOpenedOn() {
        let tail = " — General adult reference. This is general information, not medical advice. " +
            "Use the range your clinician gave you if you have one."
        let general = testDelivered("mmHg", 90, 120, 60, 80, label: "General reference", source: "general")
        // A delivered suggestion: its note, whatever the person already set.
        XCTAssertEqual(
            "Suggested: 90–120/60–80 mmHg" + tail,
            rangeEditorNoteText(general, summaryDelivered: true, hasPersonalBounds: false, "blood_pressure", "mmHg")
        )
        // No summary and no bounds: the built-in band the fields fell back to, sourced as general.
        XCTAssertEqual(
            "Suggested: 60–100 bpm" + tail,
            rangeEditorNoteText(nil, summaryDelivered: false, hasPersonalBounds: false, "heart_rate", "bpm")
        )
        // A ready summary with no suggestion, or a person with bounds and no summary: nothing opened, no note.
        XCTAssertNil(rangeEditorNoteText(nil, summaryDelivered: true, hasPersonalBounds: false, "heart_rate", "bpm"))
        XCTAssertNil(rangeEditorNoteText(nil, summaryDelivered: false, hasPersonalBounds: true, "heart_rate", "bpm"))
    }

    func testUseSuggestedKeepsEverythingThePersonSetAndFillsTheRest() {
        let general = testDelivered("mmHg", 90, 120, 60, 80)
        // Nothing set: the suggestion exactly as received, both blood-pressure pairs.
        XCTAssertEqual(
            MetricRangeUpsert(
                member_id: "m1", metric_type: "blood_pressure", unit: "mmHg",
                low: 90, high: 120, value2_low: 60, value2_high: 80
            ),
            useSuggestedUpsert("m1", "blood_pressure", nil, nil, general)
        )
        // A personal systolic high and a target stay; the missing sides come from the suggestion.
        let mine = MetricRangeOut(
            id: "r1", member_id: "m1", metric_type: "blood_pressure", unit: "mmHg",
            high: 130, target: 115
        )
        XCTAssertEqual(
            MetricRangeUpsert(
                member_id: "m1", metric_type: "blood_pressure", unit: "mmHg",
                low: 90, high: 130, target: 115, value2_low: 60, value2_high: 80
            ),
            useSuggestedUpsert("m1", "blood_pressure", nil, mine, general)
        )
        // A suggestion that offers nothing writes nothing.
        XCTAssertNil(useSuggestedUpsert("m1", "blood_pressure", nil, mine, testDelivered("mmHg", nil, nil)))
        XCTAssertNil(useSuggestedUpsert("m1", "blood_pressure", nil, mine, nil))
    }

    func testRemoveMyRangeKeepsTheStarOfAFavouriteAndDeletesOtherwise() {
        let plain = MetricRangeOut(id: "r1", member_id: "m1", metric_type: "weight", unit: "kg", low: 60, high: 80)
        XCTAssertNil(rangeRemovalBody("m1", "weight", nil, plain))
        var starred = plain
        starred.favorite = true
        XCTAssertEqual(
            MetricRangeUpsert(member_id: "m1", metric_type: "weight", unit: "kg"),
            rangeRemovalBody("m1", "weight", nil, starred)
        )
    }

    // --- glucoseDefaultUnit (twin: web schedule.test.ts, Android TwinLogicTest.kt) --------------

    func testGlucoseDefaultUnitFollowsCountryNotTheImperialToggle() {
        XCTAssertEqual("mg/dL", glucoseDefaultUnit("US"))
        XCTAssertEqual("mg/dL", glucoseDefaultUnit("de"))
        XCTAssertEqual("mmol/L", glucoseDefaultUnit("GB"))
        XCTAssertEqual("mmol/L", glucoseDefaultUnit(nil))
        // The imperial toggle no longer forces mg/dL for glucose.
        XCTAssertEqual("mmol/L", metricDefaultUnit("blood_glucose", "imperial"))
    }

    // --- bpBandStatus (twin: web schedule.ts, Android TwinLogicTest.kt) -----------------------

    func testBpBandStatusConsidersBothValues() {
        let band = testDelivered("mmHg", 90, 120, 60, 80)
        // High diastolic alone (118/95) is High, not Normal.
        XCTAssertEqual("high", bpBandStatus(118, 95, band))
        XCTAssertEqual("high", bpBandStatus(130, 78, band))
        XCTAssertEqual("normal", bpBandStatus(118, 76, band))
        XCTAssertEqual("normal", bpBandStatus(90, 80, band)) // available edges are included
        XCTAssertEqual("low", bpBandStatus(85, 70, band))
        XCTAssertEqual("low", bpBandStatus(110, 55, band))
        // High wins a split.
        XCTAssertEqual("high", bpBandStatus(130, 55, band))
        // A missing partner is never Normal.
        XCTAssertEqual("high", bpBandStatus(130, nil, band))
        XCTAssertNil(bpBandStatus(110, nil, band))
        // A paired verdict needs BOTH pairs - a systolic-only range never says "normal" ...
        XCTAssertNil(bpBandStatus(110, nil, testDelivered("bpm", 90, 120)))
        XCTAssertNil(bpBandStatus(110, 70, testDelivered("mmHg", 90, 120)))
        // ... but still reports the outside direction.
        XCTAssertEqual("high", bpBandStatus(130, 70, testDelivered("mmHg", 90, 120)))
        XCTAssertEqual("low", bpBandStatus(85, 70, testDelivered("mmHg", 90, 120)))
        // A pair with one edge missing on a side: outside is reported, within is not.
        let halfDiastolic = testDelivered("mmHg", 90, 120, 60, nil)
        XCTAssertNil(bpBandStatus(110, 70, halfDiastolic))
        XCTAssertEqual("low", bpBandStatus(110, 55, halfDiastolic))
        XCTAssertEqual("low", bpBandStatus(85, 70, halfDiastolic))
    }

    // --- user-owned ranges: B3 one-sided bands (twin: Python measurement_policy.py, Android TwinLogicTest.kt) ---

    func testAWithinVerdictNeedsBothEdgesOfThePersonsOwnBand() {
        let both = testDelivered("mmol/L", 4, 8)
        XCTAssertEqual("normal", classifyComponent(6, both, "value"))
        XCTAssertEqual("normal", classifyComponent(4, both, "value")) // edges are included
        XCTAssertEqual("normal", classifyComponent(8, both, "value"))
        XCTAssertTrue(componentBandComplete(both, "value"))
        XCTAssertFalse(componentBandComplete(both, "value2"))
        // One edge only: the outside direction is reported, "within" never is.
        let highOnly = testDelivered("mmol/L", nil, 8)
        XCTAssertFalse(componentBandComplete(highOnly, "value"))
        XCTAssertEqual("high", classifyComponent(9, highOnly, "value"))
        XCTAssertNil(classifyComponent(8, highOnly, "value"))
        XCTAssertNil(classifyComponent(1, highOnly, "value"))
        let lowOnly = testDelivered("mmol/L", 4, nil)
        XCTAssertEqual("low", classifyComponent(3, lowOnly, "value"))
        XCTAssertNil(classifyComponent(4, lowOnly, "value"))
        XCTAssertNil(classifyComponent(99, lowOnly, "value"))
        // No edge at all (nothing the person set): no verdict.
        XCTAssertNil(classifyComponent(6, testDelivered("mmol/L", nil, nil), "value"))
        // classifyRange follows the same rule for a single value.
        XCTAssertNil(classifyRange(7, nil, highOnly))
        XCTAssertEqual("high", classifyRange(9, nil, highOnly))
    }

    func testOneSidedBandsGiveNoShareAndNoWithinTile() {
        // Time-in-range shares need both edges (the server suppresses `range_shares` for a one-sided band).
        XCTAssertNil(rangeDistribution([1, 2, 3], 2, nil))
        XCTAssertNil(rangeDistribution([1, 2, 3], nil, 2))
        XCTAssertNil(rangeDistribution([1, 2], nil, nil))
        XCTAssertEqual(RangeDist(below: 33, within: 33, above: 33), rangeDistribution([1, 2, 3], 2, 2))
        // A paired share needs all four edges.
        let oneSide = bpSeries([(110, 70), (125, 75)])
        XCTAssertNil(bpRangeDistribution(oneSide, DrawableBand(low: 90, high: 120)))
        XCTAssertNil(bpRangeDistribution(oneSide, DrawableBand(low: 90, high: 120, value2Low: 60)))
        XCTAssertNotNil(bpRangeDistribution(oneSide, DrawableBand(low: 90, high: 120, value2Low: 60, value2High: 80)))
    }

    func testTheSuggestionNoteShowsForAnyAvailableEdge() {
        func suggestion(_ low: Double?, _ high: Double?, _ low2: Double? = nil, _ high2: Double? = nil) -> ResolvedRangeOut {
            testDelivered("mmHg", low, high, low2, high2, label: "General reference", source: "general")
        }
        let tail = " — General adult reference. This is general information, not medical advice. " +
            "Use the range your clinician gave you if you have one."
        // Both edges (and both pairs) read through the band formatter; one edge is "≥ X" / "≤ X" (web/Android twin).
        XCTAssertEqual("90–120/60–80", suggestionBandText(drawableBand(suggestion(90, 120, 60, 80))))
        XCTAssertEqual("Suggested: 90–120/60–80 mmHg" + tail, suggestionNoteText(suggestion(90, 120, 60, 80), "blood_pressure", "mmHg"))
        // One edge: still offered.
        XCTAssertEqual("≥ 90", suggestionBandText(drawableBand(suggestion(90, nil))))
        XCTAssertEqual("≤ 120", suggestionBandText(drawableBand(suggestion(nil, 120))))
        XCTAssertEqual("Suggested: ≥ 3.9 mmol/L" + tail, suggestionNoteText(testDelivered("mmol/L", 3.9, nil, label: "General reference", source: "general"), "blood_glucose", "mmol/L"))
        // The person set the systolic pair; only the diastolic pair is suggested.
        XCTAssertEqual("—/60–80", suggestionBandText(drawableBand(suggestion(nil, nil, 60, 80))))
        XCTAssertEqual("Suggested: —/60–80 mmHg" + tail, suggestionNoteText(suggestion(nil, nil, 60, 80), "blood_pressure", "mmHg"))
        XCTAssertEqual("≥ 90/60–80", suggestionBandText(drawableBand(suggestion(90, nil, 60, 80))))
        // No available edge at all: nothing to offer, no note.
        XCTAssertNil(suggestionBandText(drawableBand(suggestion(nil, nil))))
        XCTAssertNil(suggestionNoteText(suggestion(nil, nil), "blood_pressure", "mmHg"))
    }

    func testTheRangeCaptionShowsAnyAvailableEdge() {
        func band(_ low: Double?, _ high: Double?, _ low2: Double? = nil, _ high2: Double? = nil) -> DrawableBand {
            DrawableBand(low: low, high: high, value2Low: low2, value2High: high2)
        }
        XCTAssertEqual("Range 3.9–10 mmol/L · your range", rangeCaptionText(band(3.9, 10), unit: "mmol/L"))
        // One edge: shown, not "No reference range".
        XCTAssertEqual("Range ≤ 10 mmol/L · your range", rangeCaptionText(band(nil, 10), unit: "mmol/L"))
        XCTAssertEqual("Range ≥ 3.9 mmol/L · your range", rangeCaptionText(band(3.9, nil), unit: "mmol/L"))
        // A blood-pressure pair reads both bands; a unitless series has no unit text.
        XCTAssertEqual("Range 90–120/60–80 mmHg · your range", rangeCaptionText(band(90, 120, 60, 80), unit: "mmHg"))
        XCTAssertEqual("Range ≥ 3 · your range", rangeCaptionText(band(3, nil), unit: nil))
        // No edge at all (a target alone is not a band): nil, so the caller says "No reference range".
        XCTAssertNil(rangeCaptionText(DrawableBand(target: 5), unit: "mmol/L"))
        XCTAssertNil(rangeCaptionText(DrawableBand(), unit: nil))
    }

    func testTheRemoveConfirmationCopy() {
        XCTAssertEqual("Remove your range?", RangeCopy.REMOVE_CONFIRM_TITLE)
        XCTAssertEqual("Readings will no longer be compared with a range until you choose one again.", RangeCopy.REMOVE_CONFIRM_BODY)
        XCTAssertEqual("Keep it", RangeCopy.KEEP_RANGE)
        XCTAssertEqual("Could not remove the range. Try again.", RangeCopy.REMOVE_FAILED)
    }

    func testOnlyARowWithBoundsOffersRemoval() {
        // A favourite-only row holds a star, not a range: nothing of theirs to remove.
        XCTAssertFalse(hasPersonalBounds(nil))
        var row = MetricRangeOut(id: "r1", member_id: "m1", metric_type: "weight", unit: "kg")
        row.favorite = true
        XCTAssertFalse(hasPersonalBounds(row))
        row.target = 70
        XCTAssertTrue(hasPersonalBounds(row))
        XCTAssertTrue(hasPersonalBounds(MetricRangeOut(id: "r2", member_id: "m1", metric_type: "blood_pressure", unit: "mmHg", value2_high: 80)))
    }

    func testTheCaptureLabelsUseTheOneRangeWording() {
        XCTAssertEqual(RangeCopy.ABOVE, CAPTURE_LABELS["high"])
        XCTAssertEqual(RangeCopy.BELOW, CAPTURE_LABELS["low"])
        XCTAssertEqual(RangeCopy.WITHIN, CAPTURE_LABELS["normal"])
        XCTAssertEqual(["Above your range", "Below your range", "Within your range"],
                       ["high", "low", "normal"].compactMap { CAPTURE_LABELS[$0] })
    }

    func testBpBandStatusIsNilWithoutADeliveredPolicy() {
        XCTAssertNil(bpBandStatus(120, 80, nil))
    }

    func testAStatusLineNeedsARangeThePersonChoseAndBothEdgesToSayWithin() throws {
        let suggestion = testDelivered("bpm", 60, 100, label: "General reference", source: "general")
        let ok = testReading("heart_rate", "bpm", 72)
        // Only a suggestion was delivered: it judges nothing.
        XCTAssertEqual("", sparkStatus("heart_rate", nil, "bpm", 72, nil, ok, try testPolicyFor(nil, ok, suggested: suggestion)).0)
        // One edge: never "Within", but the outside direction is still said.
        let highOnly = testDelivered("bpm", nil, 100)
        XCTAssertEqual("", sparkStatus("heart_rate", nil, "bpm", 72, nil, ok, try testPolicyFor(highOnly, ok)).0)
        let fast = testReading("heart_rate", "bpm", 110)
        let above = sparkStatus("heart_rate", nil, "bpm", 110, nil, fast, try testPolicyFor(highOnly, fast))
        XCTAssertEqual("Above your range", above.0)
        XCTAssertEqual("warn", above.1)
        // Both edges: the one verdict wording.
        XCTAssertEqual("Within your range · 60–100", sparkStatus("heart_rate", nil, "bpm", 72, nil, ok, try testPolicyFor(testDelivered("bpm", 60, 100), ok)).0)
    }

    // --- the sparkline tile's status line (twin: Android TwinLogicTest.kt sparkStatus, web
    //     MeasurementSparklines) -----------------------------------------------------------------

    func testABloodPressureTileNamesBothBandsBesideItsVerdict() throws {
        // "High · 90–120" under 118/95 read as a bug — 118 IS inside 90–120; the diastolic band
        // is the one it broke.
        let general = testDelivered("mmHg", 90, 120, 60, 80)
        let highReading = testReading("blood_pressure", "mmHg", 118, 95)
        let high = sparkStatus("blood_pressure", nil, "mmHg", 118, 95, highReading, try testPolicyFor(general, highReading))
        XCTAssertEqual("Above your range · 90–120/60–80", high.0)
        XCTAssertEqual("warn", high.1)
        let normalReading = testReading("blood_pressure", "mmHg", 118, 76)
        let normal = sparkStatus("blood_pressure", nil, "mmHg", 118, 76, normalReading, try testPolicyFor(general, normalReading))
        XCTAssertEqual("Within your range · 90–120/60–80", normal.0)
        XCTAssertEqual("good", normal.1)
        // A delivered personal diastolic band, a non-whole end included.
        let own = testDelivered("mmHg", 95, 125, 62.5, 82, label: "Personal target")
        let lowReading = testReading("blood_pressure", "mmHg", 110, 60)
        let low = sparkStatus("blood_pressure", nil, "mmHg", 110, 60, lowReading, try testPolicyFor(own, lowReading))
        XCTAssertEqual("Below your range · 95–125/62.5–82", low.0)
        XCTAssertEqual("warn", low.1)
        // Every other metric keeps its single band; no delivered policy says nothing (no trend words).
        let hr = testReading("heart_rate", "bpm", 72)
        XCTAssertEqual("Within your range · 60–100", sparkStatus("heart_rate", nil, "bpm", 72, nil, hr, try testPolicyFor(testDelivered("bpm", 60, 100), hr)).0)
        XCTAssertEqual("", sparkStatus("heart_rate", nil, "bpm", 72, nil, hr, .unavailable(SUMMARY_UNAVAILABLE)).0)
    }

    // --- the home-screen vitals widget's status (twin: Android TwinLogicTest.kt vitalStatus) ----

    func testTheVitalsWidgetJudgesBloodPressureOnBothValues() throws {
        let bp = testDelivered("mmHg", 90, 120, 60, 80)
        func status(_ metric: String, _ unit: String, _ v: Double, _ v2: Double?, _ range: ResolvedRangeOut) throws -> String {
            let reading = testReading(metric, unit, v, v2)
            return WidgetRefresh.vitalStatus(reading, try testPolicyFor(range, reading))
        }
        // 118/95 read "in range" on the widget while the app's own tile said High.
        XCTAssertEqual("HIGH", try status("blood_pressure", "mmHg", 118, 95, bp))
        XCTAssertEqual("IN RANGE", try status("blood_pressure", "mmHg", 118, 76, bp))
        XCTAssertEqual("LOW", try status("blood_pressure", "mmHg", 110, 55, bp))
        // A stored BP row without a checked diastolic is not computable: no widget status.
        XCTAssertEqual("", try status("blood_pressure", "mmHg", 130, nil, bp))
        XCTAssertEqual("", try status("blood_pressure", "mmHg", 110, nil, bp))
        let hr = testDelivered("bpm", 60, 100)
        XCTAssertEqual("HIGH", try status("heart_rate", "bpm", 110, nil, hr))
        XCTAssertEqual("IN RANGE", try status("heart_rate", "bpm", 72, nil, hr))
        XCTAssertEqual("LOW", try status("heart_rate", "bpm", 50, nil, hr))
        XCTAssertEqual("", WidgetRefresh.vitalStatus(testReading("weight", "kg", 82), .unavailable(SUMMARY_UNAVAILABLE)))
    }

    // --- swap / big-jump / alt-unit (twin: web measurementBounds.ts, Android TwinLogicTest.kt) --

    func testLooksSwappedFlagsAReversedBloodPressure() {
        XCTAssertTrue(looksSwapped(120, 130))
        XCTAssertTrue(looksSwapped(120, 120))
        XCTAssertFalse(looksSwapped(120, 80))
        XCTAssertFalse(looksSwapped(90, 60))
    }

    func testBigJumpFlagsOnlyImplausibleMoves() {
        XCTAssertTrue(bigJump("weight", 82.5, 260, 0))
        XCTAssertFalse(bigJump("weight", 82, 84, 30))
        XCTAssertFalse(bigJump("weight", 82, 110, 400))
        // Glucose legitimately swings — no table entry, never flags.
        XCTAssertFalse(bigJump("blood_glucose", 4, 18, 0))
    }

    func testAltUnitHintOffersTheOtherUnitForAUnitConfusion() {
        let hint = altUnitHint("weight", 181, "kg", 82.5)
        XCTAssertEqual(181.0, hint?.value)
        XCTAssertEqual("lb", hint?.unit)
        XCTAssertNil(altUnitHint("weight", 83, "kg", 82.5))
        XCTAssertNil(altUnitHint("heart_rate", 400, "bpm", 70))
    }

    // The log dialogs' soft confirm against the series' own previous reading. Pinned
    // with the same vectors in web measurementBounds.test.ts and Android TwinLogicTest.kt.
    private let jumpT: Int64 = 1_760_000_000_000
    private let jumpDay: Int64 = 86_400_000

    func testBigJumpNoteOffersTheOtherUnitOrAPlainConfirm() {
        let hint = "That's a big change from your last reading. Did you mean 181 lb?"
        let plain = "That's a big change from your last reading. Save it if it's right."
        XCTAssertEqual(hint, bigJumpNote("weight", 181, "kg", 82.5, "kg", jumpT, jumpT))
        XCTAssertEqual(plain, bigJumpNote("weight", 260, "kg", 82.5, "kg", jumpT, jumpT))
        XCTAssertNil(bigJumpNote("weight", 83.2, "kg", 82.5, "kg", jumpT, jumpT))
        // A month allows 49.5 kg of change; the same move on one day does not.
        XCTAssertNil(bigJumpNote("weight", 88, "kg", 82.5, "kg", jumpT, jumpT + 30 * jumpDay))
        XCTAssertEqual(plain, bigJumpNote("weight", 88, "kg", 82.5, "kg", jumpT, jumpT))
        // A unit slip is a unit slip however old the previous reading is.
        XCTAssertEqual(hint, bigJumpNote("weight", 181, "kg", 82.5, "kg", jumpT, jumpT + 60 * jumpDay))
        // The previous reading is compared in the canonical unit.
        XCTAssertNil(bigJumpNote("weight", 83, "kg", 182, "lb", jumpT, jumpT))
        XCTAssertEqual(
            "That's a big change from your last reading. Did you mean 5.7 ft?",
            bigJumpNote("height", 5.7, "cm", 170, "cm", jumpT, jumpT)
        )
        // No unit means the canonical one.
        XCTAssertEqual(hint, bigJumpNote("weight", 181, nil, 82.5, nil, jumpT, jumpT))
        // Metrics that legitimately swing never flag.
        XCTAssertNil(bigJumpNote("blood_glucose", 18, "mmol/L", 4, "mmol/L", jumpT, jumpT))
        XCTAssertNil(bigJumpNote("blood_pressure", 200, "mmHg", 120, "mmHg", jumpT, jumpT))
    }

    func testHasJumpRuleGatesThePreviousReadingFetch() {
        for m in ["weight", "height", "head_circumference"] { XCTAssertTrue(hasJumpRule(m), m) }
        for m in ["blood_pressure", "blood_glucose", "other", "waist"] { XCTAssertFalse(hasJumpRule(m), m) }
    }

    // The mobile log dialog's soft confirm: swap ?? jump against the SAME series' own
    // previous reading. Twin: Android TwinLogicTest.kt; web AddMeasurementDialog (which puts its
    // unusual-value prompt first — not on mobile yet).

    private func jumpReading(_ metric: String, _ value: Double, _ unit: String?, _ atMs: Int64) -> MeasurementOut {
        MeasurementOut(
            id: "\(metric)\(atMs)", member_id: "m", metric_type: metric, unit: unit,
            measured_at: ISO8601DateFormatter().string(from: Date(timeIntervalSince1970: Double(atMs) / 1000.0)),
            value: value, source: "manual",canonical_value:metricValueOrNull(metric,value,unit,metricDefinition(metric)?.canonical_unit),canonical_unit:metricDefinition(metric)?.canonical_unit,canonical_status:"ready",canonical_version:1
        )
    }

    func testTheLogDialogAsksAboutASwapBeforeAJump() {
        let swap = "Diastolic is higher than systolic — did you swap them?"
        let hint = "That's a big change from your last reading. Did you mean 181 lb?"
        let prev = jumpReading("weight", 82.5, "kg", jumpT - jumpDay)
        XCTAssertEqual(swap, measurementSoftPrompt("blood_pressure", 80, 120, "mmHg", nil, jumpT))
        XCTAssertNil(measurementSoftPrompt("blood_pressure", 120, 80, "mmHg", nil, jumpT))
        XCTAssertEqual(hint, measurementSoftPrompt("weight", 181, nil, "kg", prev, jumpT))
        // A blank unit field means the canonical unit.
        XCTAssertEqual(hint, measurementSoftPrompt("weight", 181, nil, "  ", prev, jumpT))
        // No previous reading (a first reading, the fetch still in flight or failed), or no value.
        XCTAssertNil(measurementSoftPrompt("weight", 181, nil, "kg", nil, jumpT))
        XCTAssertNil(measurementSoftPrompt("weight", nil, nil, "kg", prev, jumpT))
        // An ordinary change says nothing.
        XCTAssertNil(measurementSoftPrompt("weight", 83, nil, "kg", prev, jumpT))
    }

    func testTheSoftConfirmButtonSaysWhatItDoes() {
        // "Save anyway" used to be the label that did NOT save (it only acknowledged the prompt),
        // and the committing tap was a plain "Save". The prompt is on screen as the user types, so
        // the first tap reads "Save" and acknowledges; only the committing one says anyway.
        let prompt = "Diastolic is higher than systolic — did you swap them?"
        XCTAssertEqual("Save", softSaveLabel(nil, false))
        XCTAssertEqual("Save", softSaveLabel(nil, true))
        XCTAssertEqual("Save", softSaveLabel(prompt, false))
        XCTAssertEqual("Save anyway", softSaveLabel(prompt, true))
    }

    func testTheSharedEditorConfirmsUnusualBeforeSwapAndKeepsUrgentValuesLoggable() {
        XCTAssertEqual("220 mmHg is outside the usual entry range of 80–200 mmHg. Check the value and unit before saving.",
            measurementSoftPrompt("blood_pressure", 220, 220, "mmHg", nil, jumpT))
        XCTAssertEqual(swapPromptText, measurementSoftPrompt("blood_pressure", parseNumber("120,5"), parseNumber("130,2"), "mmHg", nil, jumpT))
        XCTAssertNil(measurementSoftPrompt("blood_pressure", 321, 120, "mmHg", nil, jumpT))
        XCTAssertEqual("41.5 °C is outside the usual entry range of 35–40 °C. Check the value and unit before saving.",
            measurementSoftPrompt("temperature", 41.5, nil, "°C", nil, jumpT))
    }

    func testTheLogDialogComparesAgainstItsOwnSeriesOnly() {
        let rows = [
            jumpReading("weight", 80, "kg", jumpT - 2 * jumpDay),
            jumpReading("height", 170, "cm", jumpT),
            jumpReading("weight", 82.5, "kg", jumpT - jumpDay),
        ]
        // The rows a just-switched metric still holds belong to the OLD series: never compare
        // against them (web's false "big change" nag for a first height after a weight).
        XCTAssertEqual(82.5, previousReading(rows, "weight")?.value)
        XCTAssertEqual(170.0, previousReading(rows, "height")?.value)
        XCTAssertNil(previousReading(rows, "head_circumference"))
        XCTAssertNil(previousReading([], "weight"))
    }

    // --- BP paired analytics (twin: web lib/analytics.ts, Android TwinLogicTest.kt) ------------

    /// An ISO instant for a LOCAL wall-clock time — the helpers bucket in the device zone.
    private func localIso(_ year: Int, _ month: Int, _ day: Int, _ hour: Int, _ minute: Int = 0) -> String {
        let date = Calendar.current.date(
            from: DateComponents(year: year, month: month, day: day, hour: hour, minute: minute)
        )!
        return ISO8601DateFormatter().string(from: date)
    }

    /// One BP reading per day at 08:00 local from 2026-01-05, oldest first.
    private func bpSeries(_ pairs: [(Double, Double?)]) -> [MeasurementOut] {
        pairs.enumerated().map { i, p in
            MeasurementOut(
                id: "bp\(i)", member_id: "m1", metric_type: "blood_pressure", unit: "mmHg",
                measured_at: localIso(2026, 1, 5 + i, 8), value: p.0, value2: p.1
            )
        }
    }

    private var bpV1: [MeasurementOut] { bpSeries([(118, 72), (132, 88), (121, 79), (128, 84), (120, 80)]) }
    private var bpV3: [MeasurementOut] { bpSeries([(118, 76), (125, nil), (131, 84)]) }
    private var bpV4: [MeasurementOut] { bpSeries([(118, 76), (131, 84), (125, nil)]) }
    private var bpV5: [MeasurementOut] { bpSeries([(118, nil), (125, nil)]) }
    private var bpSplit: [MeasurementOut] { bpSeries([(118, 95), (85, 70), (130, 55), (110, 55), (110, 70)]) }

    private func bpInsightTiles(_ s: [MeasurementOut], minor: Bool = false) -> [(String, String)] {
        metricInsightTiles("blood_pressure", s, analyzeSeries(s, false)!, "mmHg", 90, 120, false, minor)
    }

    func testDiastolicSeriesIsTheSecondValueAsItsOwnSeries() {
        let v3 = bpV3
        let dia = diastolicSeries(v3)
        XCTAssertEqual([76.0, 84.0], dia.map { $0.value })
        XCTAssertTrue(dia.allSatisfy { $0.value2 == nil })
        // The same readings, times and ids — a reading without a diastolic is dropped.
        XCTAssertEqual(["bp0", "bp2"], dia.map { $0.id })
        XCTAssertEqual([v3[0].measured_at, v3[2].measured_at], dia.map { $0.measured_at })
        XCTAssertTrue(diastolicSeries(bpV5).isEmpty)
    }

    func testBpFiguresPairTheNewestReadingAndRoundWholeMmHg() {
        XCTAssertEqual(
            BpFigures(
                latestSys: 120, latestDia: 80, meanSys: 124, meanDia: 81, // 123.8, 80.6
                minSys: 118, maxSys: 132, minDia: 72, maxDia: 88
            ),
            bpFigures(bpV1)
        )

        let v3 = bpFigures(bpV3)!
        XCTAssertEqual(125, v3.meanSys)
        XCTAssertEqual(80, v3.meanDia)
        XCTAssertEqual(131.0, v3.latestSys)
        XCTAssertEqual(84.0, v3.latestDia)
        XCTAssertEqual(76.0, v3.minDia)
        XCTAssertEqual(84.0, v3.maxDia)

        // Both halves of "Latest" come from the SAME reading — never the newest diastolic on hand.
        let v4 = bpFigures(bpV4)!
        XCTAssertEqual(125.0, v4.latestSys)
        XCTAssertNil(v4.latestDia)

        XCTAssertNil(bpFigures(bpV5))
        XCTAssertNil(bpFigures([]))
        // Half-up, never truncated.
        XCTAssertEqual(120, bpFigures(bpSeries([(119, 79), (120, 79)]))!.meanSys)
        // The newest reading is found by time, not by position…
        let v1 = bpV1
        let shuffled = bpFigures([v1[4], v1[0], v1[2], v1[1], v1[3]])!
        XCTAssertEqual(120.0, shuffled.latestSys)
        XCTAssertEqual(80.0, shuffled.latestDia)
        // …and readings taken at the same moment keep their input order.
        var first = v1[0]
        first.value = 120
        first.value2 = 80
        var later = v1[0]
        later.id = "later"
        later.value = 125
        later.value2 = 85
        XCTAssertEqual(125.0, bpFigures([first, later])!.latestSys)
    }

    func testBpKeyFigureTilesReadLikeTheWebKeyFigures() {
        let tiles = bpKeyFigureTiles(bpV1, "mmHg")
        XCTAssertEqual(["Latest", "Range"], tiles.map { $0.0 })
        XCTAssertEqual(["120/80 mmHg", "118/72–132/88 mmHg"], tiles.map { $0.1 })
        XCTAssertEqual("125/— mmHg", bpKeyFigureTiles(bpV4, "mmHg").first?.1)
        XCTAssertEqual("120/80", bpKeyFigureTiles(bpV1, nil).first?.1)
        XCTAssertTrue(bpKeyFigureTiles(bpV5, "mmHg").isEmpty)
    }

    func testBpBelowStage1PctCountsOnlyReadingsWithBothValues() {
        // 118/76 and 124/79 are below; 131/84 and 126/82 are not; 120/— has no pair and doesn't
        // count at all (the old filter read it as 120/0, "below").
        XCTAssertEqual(50, bpBelowStage1Pct(bpSeries([(118, 76), (124, 79), (131, 84), (120, nil), (126, 82)])))
        XCTAssertEqual(40, bpBelowStage1Pct(bpV1))
        // (125, —) is in neither numerator nor denominator: 1 of 2.
        XCTAssertEqual(50, bpBelowStage1Pct(bpV3))
        // Half-up: 2 of 3 is 67, not 66.
        XCTAssertEqual(67, bpBelowStage1Pct(bpSeries([(118, 76), (124, 79), (131, 84)])))
        // Strict cut-offs: 129/79 is below, 130/79 and 129/80 are not.
        XCTAssertEqual(100, bpBelowStage1Pct(bpSeries([(129, 79)])))
        XCTAssertEqual(0, bpBelowStage1Pct(bpSeries([(130, 79)])))
        XCTAssertEqual(0, bpBelowStage1Pct(bpSeries([(129, 80)])))
        XCTAssertNil(bpBelowStage1Pct(bpV5))
        XCTAssertNil(bpBelowStage1Pct([]))
    }

    func testBelow13080IsExactlyTheNormalAndElevatedCategories() {
        // The tile and the Category tile must never contradict each other on one reading value.
        // Five of each component: a mean category needs them (bpMeanSufficient).
        for sys in [100.0, 119, 120, 129, 130, 139, 140, 179, 180] {
            for dia in [60.0, 79, 80, 89, 90, 119, 120] {
                let five = bpSeries(Array(repeating: (sys, dia), count: 5))
                let category = bpInsightTiles(five).first { $0.0 == "Category" }?.1
                let below = category == "Normal" || category == "Elevated"
                XCTAssertEqual(below ? 100 : 0, bpBelowStage1Pct(five), "\(sys)/\(dia)")
            }
        }
    }

    func testRangeDistributionRoundsHalfUpLikeTheWebTwin() {
        XCTAssertEqual(RangeDist(below: 20, within: 60, above: 20), rangeDistribution([1, 2, 3, 4, 5], 2, 4))
        XCTAssertEqual(RangeDist(below: 33, within: 67, above: 0), rangeDistribution([1, 2, 3], 2, 3))
        XCTAssertEqual(RangeDist(below: 0, within: 67, above: 33), rangeDistribution([1, 2, 3], 1, 2))
        XCTAssertNil(rangeDistribution([1, 2], nil, nil))
        XCTAssertNil(rangeDistribution([], 1, 2))
    }

    func testBpMeanVerdictRequiresFiveOfEachComponent() {
        // ↔ web analytics.test.ts / Python summary policy / Android TwinLogicTest.
        for count in [0, 1, 4] {
            XCTAssertFalse(bpMeanSufficient(5, count))
            XCTAssertFalse(bpMeanSufficient(count, 5))
        }
        XCTAssertTrue(bpMeanSufficient(5, 5))
    }

    func testBpRangeDistributionCountsAReadingOutIfEitherValueIs() {
        let band = DrawableBand(low: 90, high: 120, value2Low: 60, value2High: 80)
        // 118/95 above (diastolic) · 110/70 within · 125/75 above · 85/70 below · 100/65 within
        XCTAssertEqual(
            RangeDist(below: 20, within: 40, above: 40),
            bpRangeDistribution(bpSeries([(118, 95), (110, 70), (125, 75), (85, 70), (100, 65)]), band)
        )
        XCTAssertEqual(RangeDist(below: 0, within: 40, above: 60), bpRangeDistribution(bpV1, band))
        // High wins a split.
        XCTAssertEqual(RangeDist(below: 0, within: 0, above: 100), bpRangeDistribution(bpSeries([(85, 95)]), band))
        XCTAssertEqual(RangeDist(below: 40, within: 20, above: 40), bpRangeDistribution(bpSplit, band))
        // A missing partner cannot establish a normal paired share.
        XCTAssertNil(bpRangeDistribution(bpSeries([(110, nil)]), band))
        XCTAssertNil(bpRangeDistribution(bpSeries([(125, nil)]), band))
        // ↔ web analytics.test.ts / Python summary policy / Android TwinLogicTest.
        let paired = bpSeries(Array(repeating: (110, 70), count: 100))
        XCTAssertEqual(RangeDist(below: 0, within: 100, above: 0), bpRangeDistribution(paired + bpSeries([(110, nil)]), band))
        XCTAssertEqual(RangeDist(below: 0, within: 100, above: 0), bpRangeDistribution(paired + bpSeries([(125, nil)]), band))
        // No diastolic band: a paired share needs both pairs, so there is no share at all.
        let sysOnly = DrawableBand(low: 90, high: 120)
        XCTAssertNil(bpRangeDistribution(bpSeries([(110, 95)]), sysOnly))
        // Nil without a systolic band or without readings.
        XCTAssertNil(bpRangeDistribution(bpV1, DrawableBand(value2Low: 60, value2High: 80)))
        XCTAssertNil(bpRangeDistribution([], band))
    }

    func testBpRangeCaptionNamesBothBands() {
        XCTAssertEqual(
            "Systolic 90–120 · diastolic 60–80 mmHg. A reading counts as above or below if either value is.",
            bpRangeCaption(90, 120, 60, 80, "mmHg")
        )
        XCTAssertEqual(
            "Systolic 90–120 mmHg. A reading counts as above or below if either value is.",
            bpRangeCaption(90, 120, nil, nil, "mmHg")
        )
        XCTAssertEqual(
            "Systolic 90–120 · diastolic 60–80. A reading counts as above or below if either value is.",
            bpRangeCaption(90, 120, 60, 80, "")
        )
        XCTAssertEqual(
            "Systolic 90.5–120 · diastolic 60–80. A reading counts as above or below if either value is.",
            bpRangeCaption(90.5, 120, 60, 80, nil)
        )
        XCTAssertEqual(
            "Systolic 92.5–120 · diastolic 60–85.5 mmHg. A reading counts as above or below if either value is.",
            bpRangeCaption(92.5, 120, 60, 85.5, "mmHg")
        )
        XCTAssertNil(bpRangeCaption(nil, 120, 60, 80, "mmHg"))
        XCTAssertNil(bpRangeCaption(90, nil, 60, 80, "mmHg"))
    }

    func testTheDiastolicSeriesRunsThroughTheExistingPatternHelpers() {
        func bp(_ i: Int, _ sys: Double, _ dia: Double?, _ iso: String) -> MeasurementOut {
            MeasurementOut(
                id: "p\(i)", member_id: "m1", metric_type: "blood_pressure", unit: "mmHg",
                measured_at: iso, value: sys, value2: dia
            )
        }
        let parts = [
            bp(0, 130, 80, localIso(2026, 1, 5, 2)),
            bp(1, 140, 90, localIso(2026, 1, 5, 8)),
            bp(2, 120, nil, localIso(2026, 1, 5, 8, 30)),
        ]
        let dia = partOfDayAverages(diastolicSeries(parts))
        XCTAssertEqual(80.0, dia[0].mean, accuracy: eps)
        XCTAssertEqual(1, dia[0].count)
        XCTAssertEqual(90.0, dia[1].mean, accuracy: eps)
        XCTAssertEqual(1, dia[1].count)
        // The systolic series is unchanged: Morning averages both 08:xx readings.
        let sys = partOfDayAverages(parts)
        XCTAssertEqual(130.0, sys[1].mean, accuracy: eps)
        XCTAssertEqual(2, sys[1].count)

        let days = [
            bp(0, 130, 80, localIso(2026, 1, 5, 8)),
            bp(1, 140, 90, localIso(2026, 1, 5, 20)),
            bp(2, 120, nil, localIso(2026, 1, 6, 8)),
        ]
        let week = dayOfWeekAverages(diastolicSeries(days), false)
        XCTAssertEqual("Mon", week[0].label)
        XCTAssertEqual(85.0, week[0].mean, accuracy: eps)
        XCTAssertEqual(1, week[0].count)
        XCTAssertEqual(0, week[1].count) // Tuesday's reading had no diastolic
    }

    // The same people as tests/test_report_builder.py and viewer report.test.ts.
    func testAKnownMinorIsUnder18ByEitherBirthField() {
        let today = LocalDate.parse("2026-07-01")!
        XCTAssertFalse(isKnownMinor("2008-07-01", 2008, false, nil, today))
        XCTAssertTrue(isKnownMinor("2008-07-02", 2008, false, nil, today))
        XCTAssertTrue(isKnownMinor(nil, 2009, false, nil, today))
        XCTAssertFalse(isKnownMinor(nil, 2008, false, nil, today))
        XCTAssertTrue(isKnownMinor("1988-07-02", 2016, false, nil, today))
        XCTAssertFalse(isKnownMinor(nil, nil, false, nil, today))
        XCTAssertTrue(isKnownMinor("1980-01-01", 1980, true, "1990-01-01", today))
        XCTAssertTrue(isKnownMinor("2016-01-01", 2016, true, nil, today))
        // The people list hasn't loaded or failed to load.
        XCTAssertTrue(mayBeMinor(nil))
        XCTAssertNil(minorIfRead(nil))
    }

    func testBpInsightTilesRoundTheAverageAndLabelTheStage1Share() {
        // A mean of 119.5 is 120 — "Elevated" — not a truncated 119 "Normal".
        let tiles = bpInsightTiles(bpSeries([(119, 79), (120, 79), (119, 79), (120, 79), (119.5, 79)]))
        XCTAssertEqual(["Average BP", "Category", "Below 130/80"], tiles.map { $0.0 })
        XCTAssertEqual(["120/79 mmHg", "Elevated", "100%"], tiles.map { $0.1 })
        // The stages are adults' cut-points: a known child gets the average alone.
        let five = bpSeries([(119, 79), (120, 79), (119, 79), (120, 79), (119.5, 79)])
        XCTAssertEqual(["Average BP"], bpInsightTiles(five, minor: true).map { $0.0 })
        XCTAssertEqual(["120/79 mmHg"], bpInsightTiles(five, minor: true).map { $0.1 })
        // Fewer than five of each component: no mean category (bpMeanSufficient).
        let two = bpInsightTiles(bpSeries([(119, 79), (120, 79)]))
        XCTAssertEqual(["Average BP", "Below 130/80"], two.map { $0.0 })
        // No diastolic at all: an average, no invented "/0", no share of nothing and no category.
        let sysOnly = bpInsightTiles(bpV5)
        XCTAssertEqual(["Average BP"], sysOnly.map { $0.0 })
        XCTAssertEqual(["122/— mmHg"], sysOnly.map { $0.1 })
    }

    func testEveryMobileInsightPercentageRoundsHalfUp() {
        func series(_ metric: String, _ values: [Double]) -> [MeasurementOut] {
            values.enumerated().map { i, v in
                MeasurementOut(
                    id: "\(metric)\(i)", member_id: "m1", metric_type: metric,
                    measured_at: localIso(2026, 1, 5 + i, 0), value: v
                )
            }
        }
        func tile(_ metric: String, _ s: [MeasurementOut], _ label: String, _ low: Double? = nil, _ high: Double? = nil) -> String? {
            metricInsightTiles(metric, s, analyzeSeries(s, false)!, nil, low, high, false).first { $0.0 == label }?.1
        }
        // Two of three is 67% on web (Math.round); the mobile floor division said 66%.
        // The fixed-band tiles ("In 60–100 bpm", "In 12–20 /min") are gone: only a range the person chose is compared with.
        XCTAssertNil(tile("heart_rate", series("heart_rate", [58, 72, 90]), "In 60–100 bpm"))
        XCTAssertNil(tile("respiratory_rate", series("respiratory_rate", [14, 16, 22]), "In 12–20 /min"))
        XCTAssertEqual("67%", tile("other", series("other", [3, 4, 6]), "Within range", 1, 5))
    }

    // --- body composition (web twin: schedule.ts) -----------------------------------------

    func testBodyCompositionFormulas() {
        XCTAssertEqual(22.9, computeBmi(70.0, 175.0)!, accuracy: eps) // 70 / 1.75² = 22.857 → 22.9
        XCTAssertNil(computeBmi(0.0, 175.0)) // non-positive input
        XCTAssertEqual(0.5, computeWhtr(80.0, 160.0)!, accuracy: eps)
        XCTAssertEqual(0.9, computeWhr(90.0, 100.0)!, accuracy: eps)
        XCTAssertEqual(2.4, computeBri(80.0, 180.0)!, accuracy: 0.1) // visceral-adiposity estimate
    }

    // Adult BMI cut-points only for adults. Same vectors as web analytics.test.ts /
    // Android TwinLogicTest `bmi_category_is_adult_only`.
    func testBmiCategoryIsAdultOnly() {
        XCTAssertEqual(18, ADULT_BMI_MIN_AGE)
        XCTAssertEqual("Adult BMI bands don't apply under 18 — see Growth for centiles", BMI_CHILD_NOTE)
        XCTAssertNil(bmiCategory(16.0, true))
        XCTAssertEqual("Underweight", bmiCategory(16.0))
        XCTAssertNil(bmiCategory(31.0, true))
        XCTAssertEqual("Obese", bmiCategory(31.0, false))
        // The analytics panel's tiles: a known child keeps "Latest BMI" but gets no "Category".
        let bmi = [15.8, 16.0].enumerated().map { i, v in
            MeasurementOut(
                id: "bmi\(i)", member_id: "m1", metric_type: "bmi",
                measured_at: localIso(2026, 1, 5 + i, 0), value: v
            )
        }
        func tiles(_ minor: Bool) -> [String] {
            metricInsightTiles("bmi", bmi, analyzeSeries(bmi, false)!, nil, nil, nil, false, minor).map { "\($0.0)=\($0.1)" }
        }
        XCTAssertEqual(["Latest BMI=16"], tiles(true))
        XCTAssertEqual(["Latest BMI=16", "Category=Underweight"], tiles(false))
    }

    // The body-shape cut-points are adults' too. Same vectors as web analytics.test.ts /
    // Android TwinLogicTest `body_shape_categories_are_adult_only`.
    func testBodyShapeCategoriesAreAdultOnly() {
        XCTAssertEqual("Adult waist and body-shape categories don't apply under 18.", SHAPE_CHILD_NOTE)
        XCTAssertNil(whtrCategory(0.55, true))
        XCTAssertNil(whrCategory(0.95, "female", true))
        XCTAssertNil(briCategory(3.0, true))
        XCTAssertEqual("Increased risk", whtrCategory(0.55))
        XCTAssertEqual("High risk", whrCategory(0.95, "female"))
        XCTAssertEqual("Very lean", briCategory(3.0))
    }

    // A deceased child is measured at death, like web `ageInYears` (lib/age.ts), so the BMI gate
    // keeps the note — never today's age and an adult category. Same vectors as web
    // analytics.test.ts / Android TwinLogicTest `member_age_stops_at_death_for_the_bmi_gate`.
    func testMemberAgeStopsAtDeathForTheBmiGate() {
        let child = memberAgeYears("1995-06-01", nil, true, "2000-05-01")
        XCTAssertEqual(4, child)
        XCTAssertTrue(isKnownMinor("1995-06-01", nil, true, "2000-05-01"))
        XCTAssertEqual(82, memberAgeYears(nil, 1938, true, "2020-05-01"))
        XCTAssertEqual(81, memberAgeYears("1938-06-10", nil, true, "2020-05-01"))
        XCTAssertNil(memberAgeYears(nil, 1938, true, nil))
        XCTAssertNil(memberAgeYears("1938-06-10", nil, true, nil))
        // A death recorded before the birth is no age (web returns null), never a negative one.
        XCTAssertNil(memberAgeYears("2000-06-10", nil, true, "2000-05-01"))
        XCTAssertNil(memberAgeYears(nil, 2001, true, "2000-05-01"))
    }

    // One healthy-band label on all three clients. Same vectors as web analytics.test.ts
    // `bmiCategory` "classifies each band and boundary" / Android TwinLogicTest
    // `bmi_category_labels_match_web`.
    func testBmiCategoryLabelsMatchWeb() {
        XCTAssertEqual("Underweight", bmiCategory(18.0))
        XCTAssertEqual("Healthy weight", bmiCategory(18.5))
        XCTAssertEqual("Healthy weight", bmiCategory(24.9))
        XCTAssertEqual("Overweight", bmiCategory(25.0))
        XCTAssertEqual("Overweight", bmiCategory(29.9))
        XCTAssertEqual("Obese", bmiCategory(30.0))
    }

    // The person page reads `memberAgeYears`, so a deceased person is measured at their
    // death, never today. Same vectors as web age.test.ts `ageInYears` / Android TwinLogicTest
    // `person_age_stops_at_death`.
    func testPersonAgeStopsAtDeath() {
        let today = LocalDate(year: 2026, month: 12, day: 1)
        XCTAssertEqual(88, memberAgeYears("1938-06-10", nil, false, nil, today))
        XCTAssertEqual(88, memberAgeYears(nil, 1938, false, nil, today))
        XCTAssertEqual(81, memberAgeYears("1938-06-10", nil, true, "2020-05-01", today))
        XCTAssertEqual(82, memberAgeYears(nil, 1938, true, "2020-05-01", today))
        XCTAssertNil(memberAgeYears("1938-06-10", nil, true, nil, today))
        // Born after the reference day: no age, never a negative one.
        XCTAssertNil(memberAgeYears("2027-01-01", nil, false, nil, today))
        XCTAssertNil(memberAgeYears(nil, 2027, false, nil, today))
    }

    // --- medianOf (web twin: percentiles.ts) ----------------------------------------------

    func testMedianHandlesOddEvenAndEmpty() {
        XCTAssertEqual(2.0, medianOf([3.0, 1.0, 2.0])!, accuracy: eps) // unsorted, odd
        XCTAssertEqual(2.5, medianOf([1.0, 2.0, 3.0, 4.0])!, accuracy: eps) // even → mean of middle two
        XCTAssertNil(medianOf([]))
    }

    // --- pearson (web twin: analytics.ts) -------------------------------------------------

    func testPearsonCorrelation() {
        XCTAssertEqual(1.0, pearson([1.0, 2.0, 3.0], [2.0, 4.0, 6.0])!, accuracy: eps)
        XCTAssertEqual(-1.0, pearson([1.0, 2.0, 3.0], [6.0, 4.0, 2.0])!, accuracy: eps)
        XCTAssertNil(pearson([1.0, 2.0], [1.0, 2.0])) // < 3 pairs
        XCTAssertNil(pearson([1.0, 1.0, 1.0], [1.0, 2.0, 3.0])) // zero variance
    }


    // --- REMINDER_EVENT_TYPES (twin: web schedule.ts / backend SELF_LOG_REMINDER_TYPES) ----
    // Recurring self-log nudges are kept out of the medical-history timeline and drive the
    // Reminders tab. This set went stale before (missing assessment/checkin); pin it.

    func testReminderEventTypesCoverEverySelfLogNudge() {
        for t in ["measurement", "supplement", "sleep", "cycle", "assessment", "checkin"] {
            XCTAssertTrue(REMINDER_EVENT_TYPES.contains(t), "\(t) should be a reminder type")
        }
        for t in ["appointment", "test", "screening", "vaccination", "treatment", "review"] {
            XCTAssertFalse(REMINDER_EVENT_TYPES.contains(t), "\(t) is a clinical event, not a reminder")
        }
    }

    // --- analyzeCycles pregnancy + expected-length (twin: web cycle.ts) --------------------
    // An active pregnancy suspends period/fertile predictions, and a user-declared expected
    // length seeds predictions before any average is measurable (measured average then wins).

    private func cycleLog(_ on: String) -> CycleLogOut {
        CycleLogOut(id: on, member_id: "m", logged_on: on, flow: "medium")
    }

    func testCyclePregnancySuspendsPredictions() {
        let s = analyzeCycles([cycleLog("2026-01-01")], "2026-01-10", CycleOptions(pregnant: true))
        XCTAssertEqual("PREGNANCY", s.phase.name)
        XCTAssertNil(s.nextPeriod)
        XCTAssertNil(s.daysUntilNextPeriod)
        XCTAssertNil(s.ovulation)
        XCTAssertNil(s.fertileWindow)
    }

    func testCycleExpectedLengthSeedsThenAverageWins() {
        // No average yet → expected length (30) drives the prediction.
        let one = analyzeCycles(
            [cycleLog("2026-01-01")],
            "2026-01-10",
            CycleOptions(expectedCycleLength: 30)
        )
        XCTAssertEqual("2026-01-31", one.nextPeriod) // +30, not +28
        // Default (no expected) falls back to 28.
        XCTAssertEqual("2026-01-29", analyzeCycles([cycleLog("2026-01-01")], "2026-01-10").nextPeriod)
        // Measured average (27) beats an expected 40 once two cycles exist.
        let many = analyzeCycles(
            [cycleLog("2026-01-01"), cycleLog("2026-01-28")],
            "2026-02-01",
            CycleOptions(expectedCycleLength: 40)
        )
        XCTAssertEqual(27, many.avgCycleLength)
        XCTAssertEqual("2026-02-24", many.nextPeriod) // +27, not +40
    }

    // --- avatarHue (byte-for-byte twin: web/src/lib/avatar.ts generatedAvatar) -------------
    // CLAUDE.md flags the generated-avatar hash/palette as needing to match byte-for-byte
    // across clients (a person must render the SAME colour everywhere). These expected hues
    // are computed from the identical web formula: seed = name.trim().toLowerCase();
    // h = Σ (h*31 + charCode) & 0x7fffffff; hue = AVATAR_HUES[h % 6].

    func testAvatarHueMatchesWebPaletteSelection() {
        XCTAssertEqual(38, avatarHue("Ada Lovelace"))
        XCTAssertEqual(288, avatarHue("Grace Hopper"))
        XCTAssertEqual(210, avatarHue("Alan Turing"))
        XCTAssertEqual(174, avatarHue("Katherine Johnson"))
        // Case- and whitespace-invariant (all clients trim + lowercase the seed).
        XCTAssertEqual(avatarHue("Ada Lovelace"), avatarHue("  ADA lovelace  "))
    }

    // TWIN: web avatar.test.ts ↔ Android TwinLogicTest: provider initials drop titles,
    // while the hue stays seeded on the FULL name (titles included).
    func testProviderInitialsDropTitlesButNeverChangeTheHueSeed() {
        let vectors: [(String, String)] = [
            ("Dr Alice Brown", "AB"), ("Dr. Alice Brown", "AB"),
            ("pRoF. DR. Élodie Noël", "ÉN"), ("Prof Dr Alice Brown", "AB"),
            ("  Dr.\tAlice   Brown  ", "AB"), ("Drummer Alice", "DA"),
            ("Dr Alice Brown-Smith Jr", "AB"), ("Dr\u{00a0}Alice\u{00a0}Brown", "AB"), ("Dr", "?"), ("Prof. Dr.", "?"),
            ("", "?"), ("  ", "?"),
        ]
        for (name, expected) in vectors {
            XCTAssertEqual(initials(name, provider: true), expected, name)
        }
        XCTAssertEqual(initials("Dr Alice Brown"), "DA")
        XCTAssertEqual(avatarHue("Dr Alice Brown"), 16)
        XCTAssertEqual(avatarHue("Dr. Alice Brown"), 288)
        XCTAssertEqual(avatarHue("Prof. Élodie Noël"), 152)
        XCTAssertEqual(avatarHue("Ada 😀 Lovelace"), 288)
    }

    // --- insurance tracker (twin: web/src/lib/insurance.ts) --------------------------------
    // The deductible/out-of-pocket math is computed client-side (amounts are Tier-1), so it
    // must produce the same numbers on every client. Mirrors web/src/lib/insurance.test.ts.

    private func exp(
        _ date: String, _ amount: Double, _ policyId: String? = nil,
        reimb: Bool = false, reimbursed: Double? = nil
    ) -> MedicalExpenseOut {
        MedicalExpenseOut(
            id: "e-\(date)-\(amount)",
            expense_date: date,
            category: "copay",
            amount: amount,
            reimbursable: reimb,
            reimbursed_amount: reimbursed,
            policy_id: policyId
        )
    }

    func testInsuranceYtdAndReimbursableOwed() {
        let expenses = [
            exp("2026-03-01", 100.0, "p1"),
            exp("2026-06-01", 250.0, "p1"),
            exp("2026-06-02", 40.0),
            exp("2025-12-31", 999.0, "p1"), // last year — excluded
        ]
        XCTAssertEqual(390.0, ytdOutOfPocket(expenses, 2026), accuracy: eps) // 100+250+40
        XCTAssertEqual(350.0, ytdOutOfPocket(expenses, 2026, "p1"), accuracy: eps)
        XCTAssertEqual(999.0, ytdOutOfPocket(expenses, 2025), accuracy: eps)

        let owed = [
            exp("2026-01-01", 100.0, reimb: true, reimbursed: 30.0),
            exp("2026-01-02", 50.0, reimb: true),
            exp("2026-01-03", 999.0, reimb: false),
        ]
        XCTAssertEqual(120.0, reimbursableOwed(owed), accuracy: eps) // (100-30) + 50
    }

    func testInsurancePolicyProgressClamps() {
        let expenses = [exp("2026-03-01", 100.0, "p1"), exp("2026-06-01", 250.0, "p1")]
        let p = InsurancePolicyOut(id: "p1", insurer: "Aegis", deductible: 500.0, out_of_pocket_max: 300.0)
        let prog = policyProgress(p, expenses, 2026)
        XCTAssertEqual(350.0, prog.ytd, accuracy: eps)
        XCTAssertEqual(0.7, prog.deductiblePct!, accuracy: eps) // 350/500
        XCTAssertEqual(1.0, prog.oopPct!, accuracy: eps) // 350/300 → clamped
        // No deductible/OOP set → nil pcts.
        let bare = policyProgress(InsurancePolicyOut(id: "p1", insurer: "Aegis"), expenses, 2026)
        XCTAssertNil(bare.deductiblePct)
        XCTAssertNil(bare.oopPct)
    }

    func testInsuranceLabelsAndTones() {
        XCTAssertEqual("Partially approved", claimStatusLabel("partially_approved"))
        XCTAssertEqual("good", claimStatusTone("paid"))
        XCTAssertEqual("bad", claimStatusTone("denied"))
        XCTAssertEqual("warn", claimStatusTone("appealed"))
        XCTAssertEqual("neutral", claimStatusTone("submitted"))
        XCTAssertEqual("Coinsurance", expenseCategoryLabel("coinsurance"))
        XCTAssertEqual("Dental", coverageTypeLabel("dental"))
        XCTAssertEqual("", coverageTypeLabel(nil))
    }

    // ↔ web supplements.test.ts ↔ Android TwinLogicTest: identical kind/class vectors.
    func testRegimenKindRegistryAndVocabulary() {
        let medication = [
            "analgesic": "Pain relief",
            "nsaid": "Anti-inflammatory medicine",
            "antiplatelet": "Antiplatelet",
            "antibiotic": "Antibiotic",
            "ace_inhibitor": "ACE inhibitor",
            "arb": "Angiotensin receptor blocker",
            "calcium_channel_blocker": "Calcium channel blocker",
            "beta_blocker": "Beta blocker",
            "statin": "Statin",
            "antidiabetic": "Diabetes medicine",
            "insulin": "Insulin",
            "thyroid": "Thyroid medicine",
            "ppi": "Proton pump inhibitor",
            "h2_antagonist": "H2 blocker",
            "bronchodilator": "Bronchodilator",
            "corticosteroid": "Corticosteroid",
            "leukotriene_antagonist": "Leukotriene blocker",
            "antihistamine": "Antihistamine",
            "ssri": "SSRI antidepressant",
            "antidepressant": "Antidepressant",
            "anticonvulsant": "Anticonvulsant",
            "benzodiazepine": "Benzodiazepine",
            "anticoagulant": "Anticoagulant",
            "diuretic": "Diuretic",
            "supplement_rx": "Prescribed vitamin or mineral",
            "other": "Other medicine",
        ]
        XCTAssertEqual(medication, MEDICATION_CLASS_LABELS)
        for (code, label) in medication { XCTAssertEqual(label, regimenClassLabel("medication", code)) }
        let supplement = [
            "vitamin": "Vitamin",
            "mineral": "Mineral",
            "botanical": "Botanical / herb",
            "enzyme": "Enzyme",
            "probiotic": "Probiotic",
            "amino_acid": "Amino acid",
            "fatty_acid": "Fatty acid",
            "protein": "Protein",
            "other": "Other",
        ]
        for (code, label) in supplement { XCTAssertEqual(label, regimenClassLabel("supplement", code)) }
        XCTAssertEqual("Other medicine", regimenClassLabel("medication", "vitamin"))
        XCTAssertEqual("Other medicine", regimenClassLabel("medication", "future_code"))
        XCTAssertEqual("Other supplement", regimenClassLabel("supplement", "future_code"))
        XCTAssertEqual("Other medicine", regimenClassLabel("medication", nil))
        XCTAssertEqual("Other supplement", regimenClassLabel("supplement", nil))
        XCTAssertEqual("vitamin", classifySupplement("Vitamin D"))
        XCTAssertEqual("enzyme", classifySupplement("Xylanase"))
        for kind in ["medication", "supplement"] {
            let title = kind == "medication" ? "Medication" : "Supplement"
            let v = regimenVocabulary(kind)
            XCTAssertEqual(["Add \(kind)", "\(title) added", "\(title) actions", "\(title) reminder",
                "Stop taking", "Start taking again", "Stopped taking",
                "This removes the \(kind) and its dose history.", "Keep taking",
                "Stop taking Example? Reminders will stop. Your dose history will be kept."],
                [v.add, v.added, v.actions, v.reminder, v.stop, v.start, v.stopped,
                    v.deleteDescription, v.keepTaking, v.stopConfirmation("Example")])
            XCTAssertEqual("08:10 · 1000 IU (half dose)", doseChipLabel("08:10", "1000 IU (half dose)"))
            XCTAssertEqual("Remove dose logged earlier", removeDoseLabel("logged"))
        }
    }

    // --- classifySupplement (three-way twin: web supplements.ts ↔ backend) -----------------
    // Ordered keyword rules, first match wins, then a trailing "-ase" enzyme fallback. Must
    // stay byte-for-byte identical everywhere so a supplement's ingredient class agrees.

    func testClassifySupplementMatchesWebRules() {
        XCTAssertEqual("enzyme", classifySupplement("Nattokinase"))
        XCTAssertEqual("enzyme", classifySupplement("Xylanase")) // "-ase" fallback (not in the explicit list)
        XCTAssertEqual("probiotic", classifySupplement("Lactobacillus Acidophilus"))
        XCTAssertEqual("fatty_acid", classifySupplement("Omega-3 Fish Oil"))
        XCTAssertEqual("protein", classifySupplement("Whey Protein"))
        XCTAssertEqual("vitamin", classifySupplement("Vitamin D3"))
        XCTAssertEqual("mineral", classifySupplement("Magnesium Glycinate"))
        XCTAssertEqual("amino_acid", classifySupplement("Creatine Monohydrate"))
        XCTAssertEqual("botanical", classifySupplement("Ginkgo Biloba"))
        XCTAssertEqual("other", classifySupplement("Melatonin"))
        XCTAssertEqual("other", classifySupplement(""))
        XCTAssertEqual("other", classifySupplement(nil))
    }

    func testSupportStatusLabelsAndTonesMatchWeb() {
        // Twin: Android TwinLogicTest support labels.
        XCTAssertEqual("Waiting for support", supportStatusLabel("open"))
        XCTAssertEqual("Awaiting your reply", supportStatusLabel("pending"))
        XCTAssertEqual("Resolved", supportStatusLabel("resolved"))
        XCTAssertEqual("Closed", supportStatusLabel("closed"))
        // Unknown status falls back to the RAW string on all clients.
        XCTAssertEqual("weird_status", supportStatusLabel("weird_status"))
        XCTAssertEqual(Tone.STEEL, supportStatusTone("open"))
        XCTAssertEqual(Tone.OCHRE, supportStatusTone("pending"))
        XCTAssertEqual(Tone.SAGE, supportStatusTone("resolved"))
        XCTAssertEqual(Tone.MUTED, supportStatusTone("closed"))
    }

    func testSupportCategoryLabelsMatchWeb() {
        // Twin: Android TwinLogicTest support categories.
        XCTAssertEqual("Question", supportCategoryLabel("question"))
        XCTAssertEqual("Bug report", supportCategoryLabel("bug"))
        XCTAssertEqual("Account & sign-in", supportCategoryLabel("account"))
        XCTAssertEqual("My data", supportCategoryLabel("data"))
        XCTAssertEqual("Billing", supportCategoryLabel("billing"))
        XCTAssertEqual("Other", supportCategoryLabel("other"))
        // Unknown category falls back to the RAW key on all clients.
        XCTAssertEqual("mystery", supportCategoryLabel("mystery"))
    }

    func testHrZonesMatchWeb() {
        // Twin: web/src/lib/workouts.ts resolveMaxHr / hrZoneBounds / zoneForBpm / zoneDistribution.
        XCTAssertEqual(185, resolveMaxHr(nil, 1991, 2026))
        XCTAssertEqual(190, resolveMaxHr(190, 1991, 2026)) // override wins
        XCTAssertNil(resolveMaxHr(nil, nil, 2026))
        // Karvonen with resting 50, max 200 → reserve 150; zone 1 = 50+0.5*150 .. 50+0.6*150.
        let bounds = hrZoneBounds(200, 50)
        XCTAssertEqual(125, bounds[0].low)
        XCTAssertEqual(140, bounds[0].high)
        XCTAssertEqual(185, bounds[4].low) // zone 5 low = 50 + 0.9*150
        // %max when no resting HR: zone bounds are plain fractions of max.
        let pmax = hrZoneBounds(200, nil)
        XCTAssertEqual(100, pmax[0].low)
        XCTAssertEqual(180, pmax[4].low)
        XCTAssertEqual(5, zoneForBpm(190.0, bounds))
        XCTAssertEqual(0, zoneForBpm(100.0, bounds)) // below zone 1
        XCTAssertEqual([0, 1, 0, 0, 1], zoneDistribution([145.0, 190.0], bounds))
        // RPE/RIR conversions.
        XCTAssertEqual(2, rpeToRir(8.0))
        XCTAssertEqual(8.0, rirToRpe(2), accuracy: 0.001)
    }


    // Same literal vectors as sleep.test.ts and TwinLogicTest.kt.
    func testSleepSemanticsVectorsMatchWeb() {
        let u = SleepEntryOut(id:"u", member_id:"p1", night_of:"2026-07-02", source:"manual",
            sleep_start:"2026-07-01T23:00:00Z", sleep_end:"2026-07-02T07:00:00Z",
            duration_min:480, duration_basis:"unknown", in_bed_min:480, legacy_duration_min:nil,
            quality:4, awakenings:4, nocturia:0, latency_min:60, journal:nil,
            tz_offset_min:nil, stages:nil, source_app:nil)
        var r=u; r.id="r"; r.night_of="2026-07-03"; r.duration_min=420; r.duration_basis="reported"
        var d=u; d.id="d"; d.night_of="2026-07-04"; d.duration_min=390; d.duration_basis="device"
        XCTAssertEqual("Reported asleep",sleepDurationLabel(r)); XCTAssertEqual("Recorded asleep",sleepDurationLabel(d))
        XCTAssertEqual("Time in bed 8h",sleepDurationText(u))
        XCTAssertNil(eligibleAsleepMinutes(u)); XCTAssertNil(timedEfficiency(u)); XCTAssertNil(timedEfficiency(r))
        XCTAssertEqual(81.25,timedEfficiency(d)!,accuracy:1e-9)
        var bad=d; bad.duration_min=600; XCTAssertNil(timedEfficiency(bad))
        let s=summarise([u,r,d])
        XCTAssertEqual(4,s.quality!,accuracy:1e-9); XCTAssertEqual(60,s.latency!,accuracy:1e-9)
        XCTAssertEqual(4,s.awakenings!,accuracy:1e-9); XCTAssertEqual(0,s.nocturia!,accuracy:1e-9)
        XCTAssertEqual(405,s.duration!,accuracy:1e-9); XCTAssertEqual(2,s.eligibleNights)
        XCTAssertEqual(480,s.inBedDuration!,accuracy:1e-9); XCTAssertEqual(3,s.inBedNights); XCTAssertEqual(3,s.nightsLogged)
        XCTAssertEqual(150,sleepDebt([u,r,d],480)!,accuracy:1e-9)
        XCTAssertNil(shortNightThreshold([u,r,d],minNights:3))
        XCTAssertEqual(397.5,shortNightThreshold([u,r,d],minNights:2)!,accuracy:1e-9)
        let fallback = summarise([u])
        XCTAssertNil(fallback.duration); XCTAssertEqual(0,fallback.eligibleNights)
        XCTAssertEqual(480,fallback.inBedDuration); XCTAssertEqual(1,fallback.inBedNights); XCTAssertEqual(1,fallback.nightsLogged)
        XCTAssertEqual(4,fallback.quality); XCTAssertEqual(60,fallback.latency)
        XCTAssertEqual(4,fallback.awakenings); XCTAssertEqual(0,fallback.nocturia)
        XCTAssertNil(sleepDebt([u],480))
        XCTAssertEqual("in_bed",sleepDurationMetric([u]).key)
        XCTAssertEqual([7,6.5],[u,r,d].compactMap { sleepDurationMetric([d]).extract($0).map { $0/60 } })
        XCTAssertEqual(8,sleepDurationMetric([u]).extract(u)!/60,accuracy:1e-9)
        XCTAssertEqual(2,summarise([r,r,d]).eligibleNights); XCTAssertEqual(2,summarise([r,r,d]).inBedNights)
        let empty = summarise([])
        XCTAssertNil(empty.duration); XCTAssertNil(empty.inBedDuration)
        XCTAssertEqual(0,empty.eligibleNights); XCTAssertEqual(0,empty.inBedNights); XCTAssertEqual(0,empty.nightsLogged)
        XCTAssertNil(empty.quality); XCTAssertNil(empty.latency); XCTAssertNil(empty.awakenings); XCTAssertNil(empty.nocturia)
        for basis in [nil,"future"] { var e=d; e.duration_basis=basis; XCTAssertNil(eligibleAsleepMinutes(e)) }
        var only=r; only.sleep_start=nil; only.sleep_end=nil; XCTAssertEqual(420,eligibleAsleepMinutes(only)!,accuracy:1e-9)
        for v in [0,-1,Double.nan,Double.infinity,1441] { var e=d; e.duration_min=v; XCTAssertNil(eligibleAsleepMinutes(e)) }
        XCTAssertNil(shortNightThreshold((1...14).map { i in var e=u; e.night_of="2026-07-\(i)"; return e }))
        XCTAssertEqual(420,shortNightThreshold((1...14).map { i in var e=r; e.night_of="2026-07-\(i)"; return e })!,accuracy:1e-9)
        for (start,end,minutes) in [
            ("2026-03-28T23:00:00+00:00","2026-03-29T07:00:00+01:00",420.0),
            ("2026-10-24T23:00:00+01:00","2026-10-25T07:00:00+00:00",540.0),
            ("2026-07-01T23:00:00+05:45","2026-07-02T07:00:00+05:45",480.0),
            ("2026-07-01T23:00:00","2026-07-02T07:00:00",480.0)] {
            var e=d; e.sleep_start=start; e.sleep_end=end; e.in_bed_min=999
            XCTAssertEqual(minutes,inBedMinutes(e)!,accuracy:1e-9)
        }
        var staged=d; staged.duration_min=420; staged.stages=[
            SleepStage(stage:"light",start:"2026-07-01T23:00:00Z",end:"2026-07-02T06:00:00Z"),
            SleepStage(stage:"awake",start:"2026-07-02T06:00:00Z",end:"2026-07-02T07:00:00Z")]
        XCTAssertEqual(87.5,holisticSleepQuality(staged,[],[])!.efficiencyPct!,accuracy:1e-9)
        var unknownStages=staged; unknownStages.duration_basis="unknown"; XCTAssertNil(holisticSleepQuality(unknownStages,[],[]))
        XCTAssertEqual(420,deviceStageMinutes(staged)!,accuracy:1e-9); XCTAssertEqual(87.5,timedEfficiency(staged)!,accuracy:1e-9)
        var overlap=staged; overlap.stages!.append(SleepStage(stage:"deep",start:"2026-07-01T23:00:00Z",end:"2026-07-02T07:00:00Z"))
        XCTAssertNil(deviceStageMinutes(overlap))
        var invalid=staged; invalid.stages=[SleepStage(stage:"light",start:"bad",end:"2026-07-02T07:00:00Z")]; XCTAssertNil(deviceStageMinutes(invalid))
        invalid.stages=[]; XCTAssertNil(deviceStageMinutes(invalid))
        let unknown=(0...6).map { i in var e=rdNight(480,"2026-07-\(20-i)"); e.duration_basis="unknown"; return e }
        XCTAssertNil(computeReadiness(ReadinessInput(sleep:unknown,subjective:15,on:ON)))
        let hrv=rdBaseline("hrv",HRV_BASE)+[rdOnDay("hrv",50)]
        XCTAssertFalse(computeReadiness(ReadinessInput(hrv:hrv,sleep:unknown,subjective:15,on:ON))!.contributors.contains { $0.key=="sleep" })
    }

    // --- holistic sleep quality (web twin: sleep.ts holisticSleepQuality) ------------------

    func testHolisticSleepQualityMatchesWebTwin() {
        let start = "2026-07-01T23:00:00Z"
        let end = "2026-07-02T07:00:00Z"
        func entry(hasTimes: Bool = true) -> SleepEntryOut {
            SleepEntryOut(
                id: "s1", member_id: "p1", night_of: "2026-07-02", source: "device",
                sleep_start: hasTimes ? start : nil, sleep_end: hasTimes ? end : nil
            )
        }
        func series(_ values: [Double]) -> [MeasurementOut] {
            let iso = ISO8601DateFormatter()
            let s = iso.date(from: start)!.timeIntervalSince1970 * 1000
            let e = iso.date(from: end)!.timeIntervalSince1970 * 1000
            let step = (e - s) / Double(values.count)
            return values.enumerated().map { i, v in
                let at = Date(timeIntervalSince1970: (s + Double(i) * step) / 1000)
                return MeasurementOut(
                    id: "m\(i)", member_id: "p1", metric_type: "heart_rate",
                    measured_at: ISO8601DateFormatter().string(from: at), value: v,canonical_value:v,canonical_unit:"bpm",canonical_status:"ready",canonical_version:1
                )
            }
        }
        // Untimed night → nil; no sensor data → nil.
        XCTAssertNil(holisticSleepQuality(entry(hasTimes: false), [], []))
        XCTAssertNil(holisticSleepQuality(entry(), [], []))

        let win = nightWindow(entry())!
        let hr = series([60.0, 58.0, 55.0, 52.0, 50.0, 48.0, 50.0, 54.0, 58.0, 60.0, 56.0, 52.0])
        let spo2 = series([97.0, 97.0, 96.0, 97.0, 98.0, 97.0, 97.0, 96.0, 97.0, 97.0, 98.0, 97.0])
        let q = holisticSleepQuality(entry(), samplesInWindow(hr, win), samplesInWindow(spo2, win))!
        XCTAssertTrue(q.sensors.contains("heart rate"))
        XCTAssertTrue(q.sensors.contains("SpO2"))
        XCTAssertEqual("restful", q.band)
        XCTAssertTrue(q.score >= 75)
        XCTAssertFalse(q.concern)
        XCTAssertEqual(96.0, q.spo2Min!, accuracy: 1e-9)
    }

    // --- hypnogram per-stage totals: SAME worked night as web
    // `Hypnogram.test.tsx` and Android `TwinLogicTest.kt`, so all three pin one example. -------
    func testHypnogramLaneTotalsMatchWebTwin() {
        let night = [
            SleepStage(stage: "light", start: "2026-02-15T23:12:00Z", end: "2026-02-16T00:00:00Z"), // 48m
            SleepStage(stage: "deep", start: "2026-02-16T00:00:00Z", end: "2026-02-16T02:00:00Z"), // 2h
            SleepStage(stage: "rem", start: "2026-02-16T02:00:00Z", end: "2026-02-16T03:00:00Z"), // 1h
            SleepStage(stage: "awake", start: "2026-02-16T03:00:00Z", end: "2026-02-16T03:10:00Z"), // 10m
            SleepStage(stage: "light", start: "2026-02-16T03:10:00Z", end: "2026-02-16T07:04:00Z"), // 3h54m
        ]
        let rows = hypnogramLaneTotals(night)
        // Table order Deep→Light→REM→Awake, never the physiological guess.
        XCTAssertEqual(["Deep", "Light", "REM", "Awake"], rows.map { $0.lane })
        // Light totals 48m + 3h54m = 4h42m; Deep a whole hour drops "0m"; Awake is sub-hour but
        // still goes through fmtDuration, never a raw "10m".
        XCTAssertEqual(["2h", "4h 42m", "1h", "0h 10m"], rows.map { $0.durationLabel })
        // 472 total minutes: Deep 120/472=25.4%→25, Light 282/472=59.7%→60, REM 60/472=12.7%→13,
        // Awake 10/472=2.1%→2.
        XCTAssertEqual(["25%", "60%", "13%", "2%"], rows.map { $0.percentLabel })
    }

    // TWIN: web sleep.test.ts ↔ Android TwinLogicTest.kt.
    func testFmtDurationRoundsTotalMinutesBeforeSplittingHours() {
        XCTAssertEqual(fmtDuration(449.7), "7h 30m")
        XCTAssertEqual(fmtDuration(450), "7h 30m")
        XCTAssertEqual(fmtDuration(479.6), "8h")
        XCTAssertEqual(fmtDuration(59.6), "1h")
        XCTAssertEqual(fmtDuration(480), "8h")
        XCTAssertEqual(fmtDuration(nil), "—")
    }

    // --- exercise revamp twins (web twin: workouts.ts) ------------------------
    // Plate/warm-up/streak/ACWR/progression/duration math is client-side by design (the
    // server can't read decrypted workouts), so these pin the cross-client contract.
    // Mirrors android TwinLogicTest.kt + web workouts.test.ts — keep the vectors identical.

    private func wset(
        _ w: Double? = nil, _ r: Int? = nil, type: String = "working",
        completed: Bool = true, durationSec: Int? = nil, rpe: Double? = nil
    ) -> WorkoutSetDto {
        WorkoutSetDto(
            id: nil, set_type: type, completed: completed, weight: w, reps: r,
            distance_m: nil, duration_seconds: durationSec, rpe: rpe, rir: nil, note: nil
        )
    }

    private func wsession(
        _ on: String, _ sets: [WorkoutSetDto] = [], started: String? = nil, ended: String? = nil
    ) -> WorkoutSessionOut {
        WorkoutSessionOut(
            id: "s-\(on)-\(started ?? "")",
            member_id: "m",
            performed_on: on,
            started_at: started,
            ended_at: ended,
            exercises: sets.isEmpty ? [] : [
                WorkoutExerciseDto(
                    id: nil, catalog_item_id: nil, name: "Bench Press",
                    superset_group: nil, rest_seconds: nil, note: nil, sets: sets
                ),
            ]
        )
    }


/* WORKOUT_SECONDS_VECTORS_V1_BEGIN
[
{"name":"route wins","started_at":"2026-10-16T10:00:00Z","ended_at":"2026-10-16T10:32:30Z","duration_min":40,"moving_seconds":1950,"source":"strava","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"route zero wins","started_at":"2026-10-16T10:00:00Z","ended_at":"2026-10-16T10:32:30Z","duration_min":40,"moving_seconds":0,"source":"strava","completed_set_seconds":0,"seconds":0,"available":true},
{"name":"vendor moving","started_at":"2026-10-16T10:00:00Z","ended_at":"2026-10-16T10:32:30Z","duration_min":32.5,"moving_seconds":null,"source":"strava","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"vendor zero","started_at":"2026-10-16T10:00:00Z","ended_at":"2026-10-16T10:32:30Z","duration_min":0,"moving_seconds":null,"source":"strava","completed_set_seconds":0,"seconds":0,"available":true},
{"name":"manual span","started_at":"2026-10-16T10:00:00Z","ended_at":"2026-10-16T10:32:30Z","duration_min":40,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"manual fractional","started_at":null,"ended_at":null,"duration_min":32.5,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"subsecond","started_at":"2026-10-16T10:00:00Z","ended_at":"2026-10-16T10:32:30.250Z","duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950.25,"available":true},
{"name":"missing","started_at":null,"ended_at":null,"duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":0,"available":false},
{"name":"reversed span fallback","started_at":"2026-10-16T10:32:30Z","ended_at":"2026-10-16T10:00:00Z","duration_min":32.5,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"bad span fallback","started_at":"not-a-date","ended_at":"2026-10-16T10:32:30Z","duration_min":32.5,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"completed sets","started_at":null,"ended_at":null,"duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":1950,"seconds":1950,"available":true},
{"name":"negative route fallback","started_at":null,"ended_at":null,"duration_min":32.5,"moving_seconds":-1,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"negative vendor fallback","started_at":"2026-10-16T10:00:00Z","ended_at":"2026-10-16T10:32:30Z","duration_min":-1,"moving_seconds":null,"source":"strava","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"invalid end fallback","started_at":"2026-10-16T10:00:00Z","ended_at":"not-a-date","duration_min":32.5,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"epoch zero","started_at":"1970-01-01T00:00:00Z","ended_at":"1970-01-01T00:32:30Z","duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"London spring","started_at":"2026-03-29T00:45:00+00:00","ended_at":"2026-03-29T02:17:30+01:00","duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"London autumn","started_at":"2026-10-25T01:45:00+01:00","ended_at":"2026-10-25T01:17:30+00:00","duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"Kathmandu","started_at":"2026-10-16T10:00:00+05:45","ended_at":"2026-10-16T10:32:30+05:45","duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"naive UTC across London spring","started_at":"2026-03-29T00:45:00","ended_at":"2026-03-29T01:17:30","duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"naive start offset end","started_at":"2026-10-16T10:00:00","ended_at":"2026-10-16T11:32:30+01:00","duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"offset start naive end","started_at":"2026-10-16T15:45:00+05:45","ended_at":"2026-10-16T10:32:30","duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"editor minutes round trip","started_at":null,"ended_at":null,"duration_min":8.416666666666666,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":505,"available":true,"distance_m":2000,"pace":"4:13 /km"},
{"name":"millisecond pace boundary","started_at":"2026-10-16T10:00:00.000600Z","ended_at":"2026-10-16T10:32:27.400400Z","duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1947.4,"available":true,"distance_m":5200,"pace":"6:15 /km"},
{"name":"negative epoch millisecond floor","started_at":"1969-12-31T23:59:59.999600Z","ended_at":"1970-01-01T00:00:00.000400Z","duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":0.001,"available":true}
]
WORKOUT_SECONDS_VECTORS_V1_END */
    func testWorkoutExactSecondsVectors() {
        let vectors: [(String, String?, String?, Double?, Int, String, Int?, Double)] = [
            ("route wins", "2026-10-16T10:00:00Z", "2026-10-16T10:32:30Z", 40, 0, "strava", 1950, 1950),
            ("route zero wins", "2026-10-16T10:00:00Z", "2026-10-16T10:32:30Z", 40, 0, "strava", 0, 0),
            ("vendor moving", "2026-10-16T10:00:00Z", "2026-10-16T10:32:30Z", 32.5, 0, "strava", nil, 1950),
            ("vendor zero", "2026-10-16T10:00:00Z", "2026-10-16T10:32:30Z", 0, 0, "strava", nil, 0),
            ("manual span", "2026-10-16T10:00:00Z", "2026-10-16T10:32:30Z", 40, 0, "manual", nil, 1950),
            ("manual fractional", nil, nil, 32.5, 0, "manual", nil, 1950),
            ("subsecond", "2026-10-16T10:00:00Z", "2026-10-16T10:32:30.250Z", nil, 0, "manual", nil, 1950.25),
            ("missing", nil, nil, nil, 0, "manual", nil, 0),
            ("reversed span fallback", "2026-10-16T10:32:30Z", "2026-10-16T10:00:00Z", 32.5, 0, "manual", nil, 1950),
            ("bad span fallback", "not-a-date", "2026-10-16T10:32:30Z", 32.5, 0, "manual", nil, 1950),
            ("completed sets", nil, nil, nil, 1950, "manual", nil, 1950),
            ("negative route fallback", nil, nil, 32.5, 0, "manual", -1, 1950),
            ("negative vendor fallback", "2026-10-16T10:00:00Z", "2026-10-16T10:32:30Z", -1, 0, "strava", nil, 1950),
            ("invalid end fallback", "2026-10-16T10:00:00Z", "not-a-date", 32.5, 0, "manual", nil, 1950),
            ("epoch zero", "1970-01-01T00:00:00Z", "1970-01-01T00:32:30Z", nil, 0, "manual", nil, 1950),
            ("London spring", "2026-03-29T00:45:00+00:00", "2026-03-29T02:17:30+01:00", nil, 0, "manual", nil, 1950),
            ("London autumn", "2026-10-25T01:45:00+01:00", "2026-10-25T01:17:30+00:00", nil, 0, "manual", nil, 1950),
            ("Kathmandu", "2026-10-16T10:00:00+05:45", "2026-10-16T10:32:30+05:45", nil, 0, "manual", nil, 1950),
            ("naive UTC across London spring", "2026-03-29T00:45:00", "2026-03-29T01:17:30", nil, 0, "manual", nil, 1950),
            ("naive start offset end", "2026-10-16T10:00:00", "2026-10-16T11:32:30+01:00", nil, 0, "manual", nil, 1950),
            ("offset start naive end", "2026-10-16T15:45:00+05:45", "2026-10-16T10:32:30", nil, 0, "manual", nil, 1950),
            ("editor minutes round trip", nil, nil, 8.416666666666666, 0, "manual", nil, 505),
            ("millisecond pace boundary", "2026-10-16T10:00:00.000600Z", "2026-10-16T10:32:27.400400Z", nil, 0, "manual", nil, 1947.4),
            ("negative epoch millisecond floor", "1969-12-31T23:59:59.999600Z", "1970-01-01T00:00:00.000400Z", nil, 0, "manual", nil, 0.001),
        ]
        for (name, start, end, minutes, sets, source, moving, seconds) in vectors {
            XCTAssertEqual(sessionDurationSecondsK(start, end, minutes, sets, source, moving), seconds, accuracy: eps, name)
            XCTAssertEqual(sessionDurationMinutesK(start, end, minutes, sets, source, moving), seconds / 60, accuracy: eps, name)
        }
        for source in ["manual", "strava"] {
            let seconds = sessionDurationSecondsK(nil, nil, 505.0 / 60, 0, source)
            XCTAssertEqual(seconds, 505)
            XCTAssertEqual(formatPaceForSystem(2000, seconds, "metric"), "4:13 /km")
            for invalid in [Double.nan, Double.infinity, -Double.infinity, -0.000001] {
                XCTAssertEqual(sessionDurationSecondsK(nil, nil, invalid, 1950, source), 1950)
            }
        }
    }

    func testStravaMovingDurationAndRouteEstimateLabels() {
        XCTAssertEqual(30.0, sessionDurationMinutesK("2026-10-05T10:00:00Z", "2026-10-05T11:00:00Z", 30.0, 0, "strava"), accuracy: eps)
        XCTAssertEqual(60.0, sessionDurationMinutesK("2026-10-05T10:00:00Z", "2026-10-05T11:00:00Z", 30.0, 0), accuracy: eps)
        XCTAssertEqual(0.0, sessionDurationMinutesK(nil, nil, 0.0, 0, "strava"), accuracy: eps)
        XCTAssertEqual(60.0, sessionDurationMinutesK("2026-10-05T10:00:00Z", "2026-10-05T11:00:00Z", nil, 0, "strava"), accuracy: eps)
        XCTAssertEqual("Moving", movingTimeLabel("strava", 30.0))
        XCTAssertEqual("Moving", movingTimeLabel("strava", 0.0))
        XCTAssertEqual("Moving (estimated)", movingTimeLabel("strava", nil))
        XCTAssertEqual("Moving (estimated)", movingTimeLabel("device", 30.0))
        var ride = wsession("2026-10-05", started: "2026-10-05T10:00:00Z", ended: "2026-10-05T11:00:00Z")
        ride.source = "strava"
        ride.duration_min = 30.0
        XCTAssertEqual(30, sessionMinutes(ride))
        ride.duration_min = 0.0
        XCTAssertEqual(0, sessionMinutes(ride))
        XCTAssertEqual(0.0, sessionLoad(ride), accuracy: eps)
        // TWIN: workouts.test.ts / TwinLogicTest.kt — 1830 s, exact duration and load at RPE 6.
        ride.duration_min = 30.5
        ride.moving_seconds = 1830
        XCTAssertEqual(30.5, sessionMinutes(ride), accuracy: eps)
        XCTAssertEqual(183.0, sessionLoad(ride), accuracy: eps)
        ride.duration_min = 0
        XCTAssertEqual(183.0, sessionLoad(ride), accuracy: eps)
        ride.duration_min = nil
        XCTAssertEqual(183.0, sessionLoad(ride), accuracy: eps)
        ride.source = "manual"
        ride.duration_min = 30.5
        XCTAssertEqual(183.0, sessionLoad(ride), accuracy: eps)
        ride.moving_seconds = nil
        XCTAssertEqual(360.0, sessionLoad(ride), accuracy: eps)
    }

    func testPlateBreakdownMatchesSpec() {
        // Metric: bar 20 kg, greedy plates/side 25/20/15/10/5/2.5/1.25.
        let m100 = plateBreakdown(100.0, "metric")
        XCTAssertEqual("kg", m100.unit)
        XCTAssertEqual(20.0, m100.bar, accuracy: eps)
        XCTAssertEqual([25.0, 15.0], m100.perSide)
        XCTAssertEqual(0.0, m100.remainder, accuracy: eps)
        XCTAssertEqual([25.0, 15.0, 1.25], plateBreakdown(102.5, "metric").perSide)
        XCTAssertEqual([10.0, 2.5, 1.25], plateBreakdown(47.5, "metric").perSide)
        // Non-loadable remainder is surfaced, never silently rounded.
        let m21 = plateBreakdown(21.0, "metric")
        XCTAssertTrue(m21.perSide.isEmpty)
        XCTAssertEqual(0.5, m21.remainder, accuracy: eps)
        // At/below the empty bar → nothing to load.
        XCTAssertTrue(plateBreakdown(15.0, "metric").perSide.isEmpty)
        XCTAssertEqual(0.0, plateBreakdown(15.0, "metric").remainder, accuracy: eps)
        // Imperial computes in lb-space: bar 45 lb, plates 45/35/25/10/5/2.5.
        let i225 = plateBreakdown(225 * KG_PER_LB, "imperial")
        XCTAssertEqual("lb", i225.unit)
        XCTAssertEqual(45.0, i225.bar, accuracy: eps)
        XCTAssertEqual([45.0, 45.0], i225.perSide)
        XCTAssertEqual(0.0, i225.remainder, accuracy: eps)
    }

    func testPlateBreakdownThroughTheRealInputPath() {
        // CANONICAL cross-client vectors (mirrored in web workouts.test.ts): the target is
        // snapped to the display grid (0.5 lb / 0.25 kg) BEFORE the greedy loop, and the
        // running per-side remainder re-rounds to 2 dp after each plate — so an entered
        // 225 lb, stored as displayWeightToKg's 3 dp kg, still loads exactly 2×45/side.
        let stored225 = displayWeightToKg(225.0, "imperial")
        XCTAssertEqual(102.058, stored225, accuracy: eps) // 3 dp canonical kg (web displayToKg twin)
        let i = plateBreakdown(stored225, "imperial")
        XCTAssertEqual([45.0, 45.0], i.perSide)
        XCTAssertEqual(0.0, i.remainder, accuracy: eps)
        // The float-noise vector: 100 lb entered on web stores 45.359 kg — the snap +
        // 2 dp re-round must still load 25 + 2.5, never [25] with a 2.5 lb "remainder".
        let n = plateBreakdown(45.359, "imperial")
        XCTAssertEqual([25.0, 2.5], n.perSide)
        XCTAssertEqual(0.0, n.remainder, accuracy: eps)
        // Metric is already canonical; keep exact input precision (web / Android twins).
        XCTAssertEqual(82.5, displayWeightToKg(82.5, "metric"), accuracy: eps)
        XCTAssertEqual(0.0021, displayWeightToKg(0.0021, "metric"))
        XCTAssertEqual(0.0000001, displayWeightToKg(0.0000001, "metric"))
        XCTAssertEqual(45.359, displayWeightToKg(100.0, "imperial"), accuracy: eps)
    }

    func testWarmupLadderMatchesSpec() {
        // bar×10, 40%×8, 60%×5, 80%×3 — rounded to the smallest plate step (2.5 kg / 5 lb).
        let m100 = warmupLadder(100.0, "metric")
        XCTAssertEqual([20.0, 40.0, 60.0, 80.0], m100.map { $0.weightKg })
        XCTAssertEqual([10, 8, 5, 3], m100.map { $0.reps })
        // Steps collapsing to ≤ bar are dropped; 80% of 30 rounds 24 → 25 (2.5 kg grid).
        let m30 = warmupLadder(30.0, "metric")
        XCTAssertEqual([20.0, 25.0], m30.map { $0.weightKg })
        XCTAssertEqual([10, 3], m30.map { $0.reps })
        // Working at/below the bar → no ladder.
        XCTAssertTrue(warmupLadder(20.0, "metric").isEmpty)
        XCTAssertTrue(warmupLadder(0.0, "metric").isEmpty)
        // Imperial: 225 lb working → 45×10, 90×8, 135×5, 180×3 (lb), each returned as
        // canonical kg ROUNDED to 3 dp (web warmupLadder/displayToKg twin semantics).
        let i225 = warmupLadder(225 * KG_PER_LB, "imperial")
        XCTAssertEqual([10, 8, 5, 3], i225.map { $0.reps })
        XCTAssertEqual(20.412, i225[0].weightKg, accuracy: eps)
        XCTAssertEqual(40.823, i225[1].weightKg, accuracy: eps)
        XCTAssertEqual(61.235, i225[2].weightKg, accuracy: eps)
        XCTAssertEqual(81.647, i225[3].weightKg, accuracy: eps)
    }

    func testWeeklyGoalStreakCountsBackwardsByIsoWeek() {
        let today = "2026-07-20" // a Monday — the current ISO week starts this day
        func week(_ start: String, _ n: Int) -> [WorkoutSessionOut] {
            (0..<n).map { wsession(addDaysW(start, Int64($0))) }
        }
        // Current week on target (3) + previous week on target + the one before short → 2.
        let a = week("2026-07-20", 3) + week("2026-07-13", 3) + week("2026-07-06", 1)
        XCTAssertEqual(2, weeklyGoalStreak(a, 3, today))
        // Current week not yet on target → count from LAST week.
        let b = week("2026-07-20", 1) + week("2026-07-13", 3) + week("2026-07-06", 3)
        XCTAssertEqual(2, weeklyGoalStreak(b, 3, today))
        XCTAssertEqual(0, weeklyGoalStreak([], 3, today))
        // Degenerate target falls back to 3 (web twin `weeklyGoalStreak`).
        XCTAssertEqual(2, weeklyGoalStreak(a, 0, today))
    }

    func testAcwrRatioBandsAndBaselineGate() {
        let today = "2026-07-20"
        func hour(_ on: String) -> WorkoutSessionOut {
            wsession(on, started: "\(on)T10:00:00Z", ended: "\(on)T11:00:00Z")
        }
        // 60 min × fallback RPE 6 = load 360 per session.
        XCTAssertEqual(360.0, sessionLoad(hour("2026-07-17")), accuracy: eps)
        XCTAssertEqual(6.0, avgSessionRpe(hour("2026-07-17")), accuracy: eps) // no RPE → fallback
        // CANONICAL: the minutes stay an UNROUNDED float (web twin) — 30.5 min × 6 = 183.0,
        // never int-rounded to 30 × 6 = 180 (an int-rounded drift flipped ACWR band edges).
        let frac = wsession("2026-07-17", started: "2026-07-17T10:00:00Z", ended: "2026-07-17T10:30:30Z")
        XCTAssertEqual(183.0, sessionLoad(frac), accuracy: eps)
        // < 21 days of history → building; the ratio still computes (web twin) but the
        // "Building your baseline" label suppresses it in the UI.
        let fresh = acwr([hour("2026-07-17")], today)
        XCTAssertTrue(fresh.building)
        XCTAssertEqual(4.0, fresh.ratio!, accuracy: eps) // acute 360 / chronic 90
        XCTAssertEqual("Building your baseline", fresh.label)
        // Even weekly cadence → acute == chronic → ratio 1.0 (productive zone).
        let steady = acwr([hour("2026-07-17"), hour("2026-07-10"), hour("2026-07-03"), hour("2026-06-26")], today)
        XCTAssertFalse(steady.building)
        XCTAssertEqual(360.0, steady.acuteLoad, accuracy: eps)
        XCTAssertEqual(360.0, steady.chronicWeeklyLoad, accuracy: eps)
        XCTAssertEqual(1.0, steady.ratio!, accuracy: eps)
        XCTAssertEqual("Productive zone — load matches what you're adapted to", steady.label)
        // A pile-on week against a thin monthly baseline → spike.
        let spike = acwr([hour("2026-07-18"), hour("2026-07-17"), hour("2026-07-16"), hour("2026-06-26")], today)
        XCTAssertEqual(3.0, spike.ratio!, accuracy: eps)
        XCTAssertEqual("Spike — big jump vs your baseline", spike.label)
        // No recent load at all → chronic < 1 → nil ratio, baseline line.
        let idle = acwr([hour("2026-05-01")], today)
        XCTAssertNil(idle.ratio)
        XCTAssertEqual("Building your baseline", idle.label)
        // Band edges (building always wins the label — web twin acwrLabel(ratio, building)).
        XCTAssertEqual("Easy week — load well below your normal", acwrLabel(0.79, false))
        XCTAssertEqual("Productive zone — load matches what you're adapted to", acwrLabel(0.8, false))
        XCTAssertEqual("Productive zone — load matches what you're adapted to", acwrLabel(1.3, false))
        XCTAssertEqual("Ramping fast — watch recovery", acwrLabel(1.5, false))
        XCTAssertEqual("Spike — big jump vs your baseline", acwrLabel(1.51, false))
        XCTAssertEqual("Building your baseline", acwrLabel(nil, false))
        XCTAssertEqual("Building your baseline", acwrLabel(1.0, true))
    }

    func testProgressionHintIsDoubleProgression() {
        // All working sets at one weight, every set ≥ 8 reps → +2.5 kg (metric).
        let up = progressionHint([wset(80.0, 8), wset(80.0, 8), wset(80.0, 8)], "metric")!
        XCTAssertEqual(3, up.sets)
        XCTAssertEqual(8, up.reps)
        XCTAssertEqual(80.0, up.weightKg, accuracy: eps)
        XCTAssertEqual(82.5, up.suggestKg!, accuracy: eps)
        // Same weight but a set below 8 reps → "add a rep" (no weight suggestion).
        let rep = progressionHint([wset(80.0, 8), wset(80.0, 8), wset(80.0, 6)], "metric")!
        XCTAssertNil(rep.suggestKg)
        XCTAssertEqual(6, rep.reps)
        // Mixed weights → no hint; warmups/incomplete sets are ignored.
        XCTAssertNil(progressionHint([wset(80.0, 8), wset(82.5, 8)], "metric"))
        let filtered = progressionHint(
            [wset(40.0, 10, type: "warmup"), wset(80.0, 8, completed: false), wset(80.0, 8), wset(80.0, 9)],
            "metric"
        )!
        XCTAssertEqual(80.0, filtered.weightKg, accuracy: eps)
        XCTAssertEqual(82.5, filtered.suggestKg!, accuracy: eps)
        XCTAssertNil(progressionHint([], "metric"))
        // Imperial suggests +5 lb (converted to kg canonically, rounded to 3 dp like the web).
        let imp = progressionHint([wset(180 * KG_PER_LB, 8), wset(180 * KG_PER_LB, 8)], "imperial")!
        XCTAssertEqual((185 * KG_PER_LB * 1000).rounded() / 1000.0, imp.suggestKg!, accuracy: 1e-9)
    }

    func testSessionDurationPrecedenceAndMmssParsing() {
        // started/ended span wins over duration_min, which wins over summed duration sets.
        XCTAssertEqual(
            30.0,
            sessionDurationMinutesK("2026-07-20T10:00:00Z", "2026-07-20T10:30:00Z", 50.0, 1200),
            accuracy: eps
        )
        XCTAssertEqual(50.0, sessionDurationMinutesK(nil, nil, 50.0, 1200), accuracy: eps)
        XCTAssertEqual(20.0, sessionDurationMinutesK(nil, nil, nil, 1200), accuracy: eps)
        XCTAssertEqual(0.0, sessionDurationMinutesK(nil, nil, nil, 0), accuracy: eps)
        // "mm:ss" / "h:mm:ss" / plain minutes all parse; garbage does not.
        XCTAssertEqual(1655, parseDurationToSecondsW("27:35"))
        XCTAssertEqual(1620, parseDurationToSecondsW("27"))
        XCTAssertEqual(1650, parseDurationToSecondsW("27.5"))
        XCTAssertEqual(3730, parseDurationToSecondsW("1:02:10"))
        // CANONICAL superset semantics, pinned on every client (web parseMinSec extends to
        // match): seconds may exceed 59 in the 2-part form, and h:mm:ss is accepted.
        XCTAssertEqual(375, parseDurationToSecondsW("5:75"))
        XCTAssertEqual(150, parseDurationToSecondsW("1:90"))
        XCTAssertNil(parseDurationToSecondsW(""))
        XCTAssertNil(parseDurationToSecondsW("abc"))
        XCTAssertNil(parseDurationToSecondsW("1:xx"))
        XCTAssertEqual("27:35", formatMmSsW(1655))
        XCTAssertEqual("0:05", formatMmSsW(5))
        // CANONICAL: zero/negative durations format as "" (web formatMinSec semantics) —
        // an input prefill, so a duration_seconds=0 set prefills EMPTY, not "0:00".
        XCTAssertEqual("", formatMmSsW(0))
        XCTAssertEqual("", formatMmSsW(-5))
    }

    func testDurationInputFilterAndCommaDecimalParse() {
        // Duration fields use a text keyboard (decimal pads have no ':');
        // retain the raw draft until the complete duration is validated.
        XCTAssertEqual("27:35", filterDurationInput("27:35"))
        XCTAssertEqual("27,5", filterDurationInput("27,5"))
        XCTAssertEqual("27m 35s", filterDurationInput("27m 35s"))
        XCTAssertEqual("abc", filterDurationInput("abc"))
        // Numeric set fields (weight/distance/RPE) parse ',' as a decimal separator so a
        // de/fr keypad's "82,5" never silently drops the value on save.
        XCTAssertEqual(82.5, parseNumW("82,5")!, accuracy: eps)
        XCTAssertEqual(82.5, parseNumW("82.5")!, accuracy: eps)
        XCTAssertEqual(82.5, parseNumW(" 82,5 ")!, accuracy: eps)
        XCTAssertNil(parseNumW("abc"))
        XCTAssertNil(parseNumW(""))
    }

    func testSessionDurationPrefillPreservesKnownZero() {
        // TWIN: web CatalogueTypeahead.test.tsx / Android TwinLogicTest.kt.
        XCTAssertEqual("0:00", sessionDurationInputW(nil, nil, 0, "manual"))
        XCTAssertEqual("", sessionDurationInputW(nil, nil, nil, "manual"))
        XCTAssertEqual("30:30", sessionDurationInputW(nil, nil, 30.5, "manual"))
    }

    func testPaceFormatsPreRoundTotalSeconds() {
        // 2 mi in 1079 s → 539.5 s/mi: rounding the TOTAL first gives "9:00", never "8:60".
        XCTAssertEqual("9:00 /mi", formatPaceForSystem(3218.688, 1079, "imperial"))
        // Metric half-second boundary: 599 s over 2 km → 299.5 s/km → "5:00 /km".
        XCTAssertEqual("5:00 /km", formatPaceForSystem(2000.0, 599, "metric"))
        XCTAssertEqual("—", formatPaceForSystem(0.0, 100, "metric"))
        XCTAssertEqual("—", formatPaceForSystem(1000.0, 0, "metric"))
    }

    func testSessionPrCountCountsOnlyVsPriorDays() {
        // TWIN: web `sessionPrCount` — bests are computed over strictly earlier sessions,
        // never the session itself, so a first-ever workout badges nothing.
        let first = wsession("2026-07-01", [wset(80.0, 8)])
        let second = wsession("2026-07-10", [wset(85.0, 8), wset(60.0, 8)])
        let history = [first, second]
        XCTAssertEqual(0, sessionPrCount(first, history))
        // 85×8 beats the prior best weight AND its e1RM (2 badges); 60×8 beats nothing.
        XCTAssertEqual(2, sessionPrCount(second, history))
    }

    func testSessionPrCountsPrecomputeMatchesPerRow() {
        // The feed's O(history) single-pass precompute must agree with sessionPrCount for
        // every row — including two sessions on the SAME day (neither sees the other).
        let h = [
            wsession("2026-07-01", [wset(80.0, 8)]),
            wsession("2026-07-05", [wset(82.5, 8), wset(80.0, 12)]),
            wsession("2026-07-05", [wset(85.0, 6)], started: "2026-07-05T10:00:00Z"),
            wsession("2026-07-10", [wset(90.0, 5), wset(50.0, 20)]),
            wsession("2026-07-12", [wset(40.0, 10, type: "warmup"), wset(88.0, 5, completed: false)]),
        ]
        let counts = sessionPrCounts(h)
        for s in h {
            XCTAssertEqual(sessionPrCount(s, h), counts[s.id], "session \(s.id)")
        }
        // Same-day sessions both compare only against 2026-07-01's bests.
        XCTAssertEqual(sessionPrCount(h[2], h), counts[h[2].id])
    }

    func testMuscleSetStatusVsRpLandmarks() {
        // TWIN: web MUSCLE_LANDMARKS / muscleSetStatus — the body heat map's colour rules
        // key off these bands, so pin them.
        XCTAssertEqual(8, MUSCLE_LANDMARKS["chest"]?.0)
        XCTAssertEqual(22, MUSCLE_LANDMARKS["chest"]?.1)
        XCTAssertEqual(4, MUSCLE_LANDMARKS["glutes"]?.0)
        XCTAssertEqual(16, MUSCLE_LANDMARKS["glutes"]?.1)
        XCTAssertEqual("low", muscleSetStatus("chest", 5.0))
        XCTAssertEqual("optimal", muscleSetStatus("chest", 8.0))
        XCTAssertEqual("optimal", muscleSetStatus("Chest", 22.0)) // case-insensitive, inclusive MRV
        XCTAssertEqual("high", muscleSetStatus("chest", 23.0))
        XCTAssertEqual("unknown", muscleSetStatus("cardio", 10.0))
    }

    func testProgressTrendBaselinePrefersPointAtLeast30DaysOlder() {
        // The trend chip compares latest vs the closest point ≥ 30 days older,
        // falling back to the earliest point.
        func pt(_ d: String) -> ProgPoint {
            ProgPoint(date: d, e1rm: 100.0, topWeight: 80.0, volume: 1000.0, topReps: 8)
        }
        let pts = [pt("2026-05-01"), pt("2026-06-15"), pt("2026-07-14"), pt("2026-07-20")]
        XCTAssertEqual("2026-06-15", progressTrendBaseline(pts)!.date) // closest ≤ 2026-06-20
        let recent = [pt("2026-07-10"), pt("2026-07-20")]
        XCTAssertEqual("2026-07-10", progressTrendBaseline(recent)!.date) // fallback: earliest
        XCTAssertNil(progressTrendBaseline([]))
    }

    // --- solo capabilities (web twin: capabilities.ts) -------------------------------------

    func testSoloCapabilitiesAreSeatAndDataAware() {
        func usage(_ memberSeats: Int?, _ membersUsed: Int, _ userSeats: Int?, _ usersUsed: Int) -> UsageOut {
            UsageOut(
                members_used: membersUsed, member_seats: memberSeats,
                users_used: usersUsed, user_seats: userSeats
            )
        }
        // No usage loaded (offline/viewer) → never solo, nothing hidden by an error.
        XCTAssertFalse(soloMembers(nil))
        XCTAssertFalse(soloUsers(nil))
        // Unlimited seats (self-hosting default, NULL) → not solo.
        XCTAssertFalse(soloMembers(usage(nil, 1, nil, 1)))
        XCTAssertFalse(soloUsers(usage(nil, 1, nil, 1)))
        // 1 seat AND 1 present → solo.
        XCTAssertTrue(soloMembers(usage(1, 1, 1, 1)))
        XCTAssertTrue(soloUsers(usage(1, 1, 1, 1)))
        // Downgrade never deletes: 1 seat but 2 present keeps every surface.
        XCTAssertFalse(soloMembers(usage(1, 2, 1, 2)))
        XCTAssertFalse(soloUsers(usage(1, 2, 1, 2)))
        // Family-tier seats (>1) → not solo, even with one person/login so far.
        XCTAssertFalse(soloMembers(usage(2, 1, 2, 1)))
        XCTAssertFalse(soloUsers(usage(2, 1, 2, 1)))
    }


    // ↔ web/src/lib/caregiver.test.ts ↔ Android TwinLogicTest.kt; Python pins the vectors.
    // CAREGIVER_COVERAGE_V1_BEGIN
    private let CAREGIVER_COVERAGE_V1 = """
    [
      ["mixed",7,4,3,2,0,0,0,0,0,"attention","2 of 7 items behind; 3 not yet assessed"],
      ["unknown",7,0,7,0,0,0,0,0,0,"coverage","7 items tracked; none assessed yet"],
      ["clear",7,7,0,0,0,0,0,0,0,"clear","0 of 7 items behind; all assessed"],
      ["none",0,0,0,0,0,0,0,0,0,"untracked","No scheduled regimen to assess"],
      ["one-unknown",1,0,1,0,0,0,0,0,0,"coverage","1 item tracked; none assessed yet"],
      ["one-clear",1,1,0,0,0,0,0,0,0,"clear","0 of 1 item behind; all assessed"],
      ["partial",7,4,3,0,0,0,0,0,0,"coverage","0 of 7 items behind; 3 not yet assessed"],
      ["one-missing",2,1,1,0,0,0,0,0,0,"coverage","0 of 2 items behind; 1 not yet assessed"],
      ["results-first",7,0,7,0,3,0,1,0,0,"review","7 items tracked; none assessed yet"],
      ["critical-first",7,0,7,0,3,0,1,1,0,"attention","7 items tracked; none assessed yet"],
      ["overdue-first",7,0,7,0,0,1,0,0,1,"attention","7 items tracked; none assessed yet"],
      ["lab-only",0,0,0,0,3,0,0,0,0,"clear","No scheduled regimen to assess"],
      ["appointment-only",0,0,0,0,0,1,0,0,0,"clear","No scheduled regimen to assess"],
      ["legacy",7,null,null,0,0,0,0,0,0,"coverage","7 items tracked; assessment coverage unavailable"]
    ]
    """
    // CAREGIVER_COVERAGE_V1_END

    private func caregiverRow() -> CaregiverMemberRow {
        var m = CaregiverMemberRow(member_id: "m", member_name: "Robin")
        m.supplements_assessed = 0
        m.supplements_unassessed = 0
        return m
    }

    func testCaregiverCoverageAndStatusVectors() throws {
        let vectors = try JSONSerialization.jsonObject(with: Data(CAREGIVER_COVERAGE_V1.utf8)) as! [[Any]]
        for v in vectors {
            let id = v[0] as! String
            var m = caregiverRow()
            m.supplements_tracked = (v[1] as! NSNumber).intValue
            m.supplements_assessed = (v[2] as? NSNumber)?.intValue
            m.supplements_unassessed = (v[3] as? NSNumber)?.intValue
            m.supplements_behind = (v[4] as! NSNumber).intValue
            m.labs_recent = (v[5] as! NSNumber).intValue
            m.appointments_tracked = (v[6] as! NSNumber).intValue
            m.abnormal_labs_recent = (v[7] as! NSNumber).intValue
            m.critical_labs_recent = (v[8] as! NSNumber).intValue
            m.overdue_reminders = (v[9] as! NSNumber).intValue
            XCTAssertEqual(caregiverStatus(m), v[10] as! String, id)
            XCTAssertEqual(caregiverCoverageLine(m), v[11] as! String, id)
        }
        for (status, label) in [
            ("attention", "Needs attention"), ("review", "Results to review"),
            ("coverage", "Assessment incomplete"), ("clear", "No flagged issues"),
            ("untracked", "Not enough logged"),
        ] {
            XCTAssertEqual(caregiverStatusLabel(status), label)
        }
    }

    func testCaregiverLegacyCoverageIsUnknownEvenWithAPercentage() {
        let cases: [(Int?, Int?)] = [(nil, nil), (nil, 0), (7, nil)]
        for (assessed, unassessed) in cases {
            var m = caregiverRow()
            m.supplements_tracked = 7
            m.supplements_assessed = assessed
            m.supplements_unassessed = unassessed
            m.supplement_adherence = 0.9
            XCTAssertEqual(caregiverStatus(m), "coverage")
            XCTAssertEqual(caregiverCoverageLine(m), "7 items tracked; assessment coverage unavailable")
            XCTAssertEqual(caregiverAdherenceValue(m.supplement_adherence), "90%")
            XCTAssertEqual(caregiverPercentCaption, "Lowest assessed item")
        }
    }

    func testCaregiverWindowAndMinimumUseServerValuesAndHalfUpRounding() {
        XCTAssertEqual(caregiverWindowLabel(14), "Over the last 14 days")
        XCTAssertEqual(caregiverWindowLabel(21), "Over the last 21 days")
        XCTAssertEqual(caregiverWindowLabel(1), "Over the last 1 day")
        XCTAssertEqual(caregiverAdherenceValue(0.505), "51%")
        XCTAssertEqual(caregiverAdherenceValue(0), "0%")
        XCTAssertEqual(caregiverAdherenceValue(1), "100%")
        XCTAssertEqual(caregiverAdherenceValue(nil), "—")
    }

    func testCaregiverScreensComeFromTheCatalogCategoriesInCatalogOrder() {
        func def(_ key: String, _ short: String, _ category: String) -> QuestionnaireDefOut {
            var d = phq9Def(key: key, category: category)
            d.short_name = short
            return d
        }
        let catalog = [
            def("phq9", "PHQ-9", "mental_health"),
            def("screen_b", "Screen B", "falls"),
            def("screen_a", "Screen A", "function"),
            def("screen_c", "Screen C", "cognition"),
        ]
        let screens = caregiverScreens(catalog)
        XCTAssertEqual(screens.map { $0.key }, ["screen_b", "screen_a", "screen_c"])
        XCTAssertEqual(screens.map { $0.label }, ["Screen B", "Screen A", "Screen C"])
        XCTAssertTrue(caregiverScreens([]).isEmpty)
    }

    func testCaregiverAddPersonRequiresKnownCapacityAndWritePermission() {
        let cases: [(UsageOut?, Bool)] = [
            (nil, false),
            (UsageOut(members_used: 1, member_seats: 1), false),
            (UsageOut(members_used: 1, member_seats: 5), true),
            (UsageOut(members_used: 5, member_seats: 5), false),
            (UsageOut(members_used: 1, member_seats: nil), true),
            (UsageOut(members_used: 2, member_seats: 1), false),
        ]
        for (usage, expected) in cases {
            XCTAssertEqual(caregiverCanAddPerson(usage, true), expected)
            XCTAssertFalse(caregiverCanAddPerson(usage, false))
        }
    }

    // --- readiness + resilience (web twin: readiness.ts) ------------------------------------
    // Mirrors web/src/lib/readiness.test.ts. The weights, the z→score mapping (70 at your own
    // baseline, not 50), the absolute sleep curve and the band thresholds ARE the cross-client
    // contract — pin the exact numbers so a drift on any side fails here.

    private let ON = "2026-07-20"
    /// A steady 10-day HRV baseline of 50ms with a little spread, so SD > 0.
    private let HRV_BASE: [Double] = [48, 52, 49, 51, 50, 52, 48, 51, 49, 50]
    private let RHR_BASE: [Double] = [55, 57, 54, 56, 55, 57, 54, 56, 55, 56]

    /// N daily readings of `metric` ending the day BEFORE ON, newest last.
    private func rdBaseline(_ metric: String, _ values: [Double], _ custom: String? = nil) -> [MeasurementOut] {
        let end = LocalDate.parse(ON)!.toEpochDay
        return values.enumerated().map { i, v in
            let day = LocalDate.ofEpochDay(end - (values.count - i)).description
            return MeasurementOut(
                id: "\(metric)-\(i)", member_id: "p1",
                metric_type: custom != nil ? "other" : metric, unit:custom != nil ? "ms" : nil,
                measured_at: "\(day)T06:00:00Z", value: v, source: "device",
                custom_metric: custom,canonical_value:custom == nil ? v : nil,canonical_unit:metricDefinition(metric)?.canonical_unit,canonical_status:custom == nil ? "ready" : "custom",canonical_version:1
            )
        }
    }

    private func rdOnDay(
        _ metric: String, _ value: Double, _ custom: String? = nil, id: String = "today"
    ) -> MeasurementOut {
        MeasurementOut(
            id: "\(metric)-\(id)", member_id: "p1",
            metric_type: custom != nil ? "other" : metric, unit:custom != nil ? "ms" : nil,
            measured_at: "\(ON)T06:00:00Z", value: value, source: "device",
            custom_metric: custom,canonical_value:custom == nil ? value : nil,canonical_unit:metricDefinition(metric)?.canonical_unit,canonical_status:custom == nil ? "ready" : "custom",canonical_version:1
        )
    }

    private func rdNight(_ durationMin: Double?, _ nightOf: String? = nil) -> SleepEntryOut {
        let n = nightOf ?? ON
        return SleepEntryOut(
            id: "s1", member_id: "p1", night_of: n, source: "device",
            sleep_start: "\(n)T23:00:00Z", sleep_end: "\(n)T07:00:00Z",
            duration_min: durationMin, duration_basis:"reported", quality: 4, awakenings: 1, nocturia: 0, latency_min: 10
        )
    }

    /// N consecutive nights of HRV ending ON.
    private func rdNights(_ values: [Double], _ custom: String? = nil) -> [MeasurementOut] {
        let end = LocalDate.parse(ON)!.toEpochDay
        return values.enumerated().map { i, v in
            let day = LocalDate.ofEpochDay(end - (values.count - 1 - i)).description
            return MeasurementOut(
                id: "n\(i)", member_id: "p1",
                metric_type: custom != nil ? "other" : "hrv",
                unit: "ms", measured_at: "\(day)T06:00:00Z", value: v, source: "device",
                custom_metric: custom,canonical_value:custom == nil ? v : nil,canonical_unit:custom == nil ? "ms" : nil,canonical_status:custom == nil ? "ready" : "custom",canonical_version:1
            )
        }
    }

    func testZToScoreAnchorsYourBaselineAtReadyNotAverage() {
        XCTAssertEqual(70.0, zToScore(0), accuracy: eps) // being normal for you is NOT a 50
        XCTAssertTrue(zToScore(1) > zToScore(0))
        XCTAssertTrue(zToScore(-1) < zToScore(0))
        XCTAssertEqual(100.0, zToScore(99), accuracy: eps) // clamped
        XCTAssertEqual(0.0, zToScore(-99), accuracy: eps)
    }

    func testSleepDurationScoreCurve() {
        // Flat 100 from 7h up — oversleeping is too confounded a signal to penalise.
        XCTAssertEqual(100.0, sleepDurationScore(7), accuracy: eps)
        XCTAssertEqual(100.0, sleepDurationScore(9.5), accuracy: eps)
        // The breakpoints ARE the contract.
        XCTAssertEqual(70.0, sleepDurationScore(6), accuracy: eps)
        XCTAssertEqual(40.0, sleepDurationScore(5), accuracy: eps)
        XCTAssertEqual(15.0, sleepDurationScore(4), accuracy: eps)
        // Monotonically falling below 7h, and never outside 0-100.
        let hours: [Double] = [6.5, 6, 5.5, 5, 4.5, 4, 3, 0]
        for i in 1..<hours.count {
            XCTAssertTrue(sleepDurationScore(hours[i]) < sleepDurationScore(hours[i - 1]))
        }
        for h in [-3.0, 0.0, 2.0, 5.0, 8.0, 24.0] {
            XCTAssertTrue(sleepDurationScore(h) >= 0.0)
            XCTAssertTrue(sleepDurationScore(h) <= 100.0)
        }
    }

    func testReadinessNeedsAtLeastOneObjectiveSignal() {
        XCTAssertNil(computeReadiness(ReadinessInput(on: ON)))
        // A check-in ALONE is just the questionnaire score — not a readiness score.
        XCTAssertNil(computeReadiness(ReadinessInput(subjective: Double(SUBJECTIVE_MAX), on: ON)))
    }

    func testReadinessScoresFromSleepAloneWhenThereIsNoWearable() {
        let r = computeReadiness(ReadinessInput(sleep: [rdNight(480)], on: ON))
        XCTAssertNotNil(r)
        XCTAssertEqual(["sleep"], r!.contributors.map { $0.key })
        XCTAssertEqual(100, r!.score) // 8h, single signal, weight renormalises to 1
    }

    func testReadinessSkipsAZSignalWithoutEnoughBaselineHistory() {
        let short = rdBaseline("hrv", Array(HRV_BASE.prefix(BASELINE_MIN_DAYS - 1)))
        let r = computeReadiness(
            ReadinessInput(hrv: short + [rdOnDay("hrv", 60)], sleep: [rdNight(480)], on: ON)
        )
        // HRV is dropped rather than scored against a noisy 6-day mean.
        XCTAssertEqual(["sleep"], r!.contributors.map { $0.key })
    }

    func testReadinessRatesHrvAgainstYourOwnBaseline() {
        let high = computeReadiness(
            ReadinessInput(hrv: rdBaseline("hrv", HRV_BASE) + [rdOnDay("hrv", 62)], on: ON)
        )
        let low = computeReadiness(
            ReadinessInput(hrv: rdBaseline("hrv", HRV_BASE) + [rdOnDay("hrv", 38)], on: ON)
        )
        XCTAssertTrue(high!.score > low!.score)
        XCTAssertEqual("good", high!.contributors[0].tone)
        XCTAssertEqual("bad", low!.contributors[0].tone)
    }

    func testReadinessInvertsRestingHeartRate() {
        // LOWER than your baseline is the good direction, so the z is negated.
        let lowRhr = computeReadiness(
            ReadinessInput(
                restingHr: rdBaseline("resting_heart_rate", RHR_BASE)
                    + [rdOnDay("resting_heart_rate", 49)],
                on: ON
            )
        )
        let highRhr = computeReadiness(
            ReadinessInput(
                restingHr: rdBaseline("resting_heart_rate", RHR_BASE)
                    + [rdOnDay("resting_heart_rate", 63)],
                on: ON
            )
        )
        XCTAssertTrue(lowRhr!.score > highRhr!.score)
        XCTAssertEqual("good", lowRhr!.contributors[0].tone)
        XCTAssertEqual("bad", highRhr!.contributors[0].tone)
    }

    func testReadinessFoldsLegacyOtherHrvRowsIntoTheHrvSeries() {
        let legacy = computeReadiness(
            ReadinessInput(hrv: rdBaseline("other", HRV_BASE, "hrv") + [rdOnDay("other", 62, "hrv")], on: ON)
        )
        let modern = computeReadiness(
            ReadinessInput(hrv: rdBaseline("hrv", HRV_BASE) + [rdOnDay("hrv", 62)], on: ON)
        )
        XCTAssertNotNil(legacy)
        XCTAssertEqual(modern!.score, legacy!.score)
    }

    func testReadinessWeightsEachBaselineDayNotEachReading() {
        // A day that happened to sync 20 readings must not outvote 20 ordinary days. Both
        // series have the same set of daily means, so they must score identically.
        let base = rdBaseline("hrv", HRV_BASE)
        var dense = base
        for i in 0..<19 {
            var copy = base[0] // re-log day 0's value at other times of the SAME day
            copy.id = "dense-\(i)"
            dense.append(copy)
        }
        let plain = computeReadiness(ReadinessInput(hrv: base + [rdOnDay("hrv", 55)], on: ON))
        let withDense = computeReadiness(ReadinessInput(hrv: dense + [rdOnDay("hrv", 55)], on: ON))
        XCTAssertEqual(plain!.score, withDense!.score)
    }

    func testReadinessAveragesSeveralReadingsOnTheScoredDay() {
        let base = rdBaseline("hrv", HRV_BASE)
        let one = computeReadiness(ReadinessInput(hrv: base + [rdOnDay("hrv", 50)], on: ON))
        let two = computeReadiness(
            ReadinessInput(
                hrv: base + [rdOnDay("hrv", 40, nil, id: "a"), rdOnDay("hrv", 60, nil, id: "b")],
                on: ON
            )
        )
        XCTAssertEqual(one!.score, two!.score) // mean(40, 60) == 50
    }

    func testReadinessExcludesTheScoredDayFromItsOwnBaseline() {
        // A wild value today must not drag the mean it is compared against.
        let r = computeReadiness(
            ReadinessInput(hrv: rdBaseline("hrv", HRV_BASE) + [rdOnDay("hrv", 200)], on: ON)
        )
        XCTAssertEqual(100.0, r!.contributors[0].score, accuracy: eps) // far above baseline, clamped
        XCTAssertTrue(r!.contributors[0].detail.contains("above your 10-day average"))
    }

    func testReadinessBlendsSignalsByWeightAndExplainsEveryOne() {
        let r = computeReadiness(
            ReadinessInput(
                hrv: rdBaseline("hrv", HRV_BASE) + [rdOnDay("hrv", 50)],
                restingHr: rdBaseline("resting_heart_rate", RHR_BASE)
                    + [rdOnDay("resting_heart_rate", 55.5)],
                sleep: [rdNight(480)],
                subjective: Double(SUBJECTIVE_MAX),
                on: ON
            )
        )
        XCTAssertEqual(["hrv", "resting_hr", "sleep", "subjective"], r!.contributors.map { $0.key })
        XCTAssertTrue(r!.sensors.contains("HRV"))
        // On baseline for HRV/RHR (70 each), perfect sleep (100) and perfect check-in (100):
        // 0.35*70 + 0.25*70 + 0.25*100 + 0.15*100 = 82.
        XCTAssertEqual(82, r!.score)
        // The score is never a bare number — every contributor carries its explanation.
        for c in r!.contributors {
            XCTAssertFalse(c.detail.isEmpty)
            XCTAssertFalse(c.label.isEmpty)
        }
        XCTAssertFalse(r!.headline.isEmpty)
    }

    func testReadinessStaysInsideZeroToHundredWithAMatchingBand() {
        let worst = computeReadiness(
            ReadinessInput(
                hrv: rdBaseline("hrv", HRV_BASE) + [rdOnDay("hrv", 5)],
                restingHr: rdBaseline("resting_heart_rate", RHR_BASE)
                    + [rdOnDay("resting_heart_rate", 120)],
                sleep: [rdNight(120)],
                subjective: 0,
                on: ON
            )
        )
        XCTAssertTrue(worst!.score >= 0)
        XCTAssertEqual("take_it_easy", worst!.band)

        let best = computeReadiness(
            ReadinessInput(
                hrv: rdBaseline("hrv", HRV_BASE) + [rdOnDay("hrv", 90)],
                restingHr: rdBaseline("resting_heart_rate", RHR_BASE)
                    + [rdOnDay("resting_heart_rate", 40)],
                sleep: [rdNight(500)],
                subjective: Double(SUBJECTIVE_MAX),
                on: ON
            )
        )
        XCTAssertTrue(best!.score <= 100)
        XCTAssertEqual("primed", best!.band)
    }

    func testReadinessIgnoresANightThatIsNotTheScoredDay() {
        XCTAssertNil(computeReadiness(ReadinessInput(sleep: [rdNight(480, "2026-07-18")], on: ON)))
    }

    func testResilienceNeedsTheMinimumValidNights() {
        XCTAssertNil(computeResilience(rdNights([50, 52, 48, 51]), ON)) // 4 < RESILIENCE_MIN_NIGHTS
    }

    func testResilienceRatesATightSeriesSteadyAndASwingingOneErratic() {
        let steady = computeResilience(rdNights([50, 51, 49, 50, 52, 50, 49]), ON)
        let erratic = computeResilience(rdNights([20, 80, 30, 95, 25, 70, 40]), ON)
        XCTAssertEqual("steady", steady!.band)
        XCTAssertEqual("erratic", erratic!.band)
        XCTAssertTrue(steady!.score > erratic!.score)
        // The raw CV rides along so the number is auditable.
        XCTAssertTrue(steady!.cvPercent > 0)
        XCTAssertTrue(steady!.cvPercent < 10)
        XCTAssertEqual(7, steady!.nights)
    }

    func testResilienceIsSelfNormalising() {
        // The whole reason CV is the right statistic: absolute HRV isn't comparable between
        // people, so a low-HRV and a high-HRV person with equal RELATIVE spread must match.
        let low = computeResilience(rdNights([20, 22, 18, 20, 22, 18, 20]), ON)
        let high = computeResilience(rdNights([80, 88, 72, 80, 88, 72, 80]), ON)
        XCTAssertEqual(low!.score, high!.score)
        XCTAssertEqual(low!.cvPercent, high!.cvPercent, accuracy: 1e-6)
    }

    func testResilienceFoldsLegacyOtherHrvRows() {
        let legacy = computeResilience(rdNights([50, 51, 49, 50, 52, 50, 49], "hrv"), ON)
        let modern = computeResilience(rdNights([50, 51, 49, 50, 52, 50, 49]), ON)
        XCTAssertEqual(modern!.score, legacy!.score)
    }

    func testResilienceIgnoresNonPositiveReadings() {
        var withJunk = rdNights([50, 51, 49, 50, 52, 50, 49])
        withJunk[0].value = 0; withJunk[0].canonical_value = 0
        // Six valid nights left — still above the minimum, and the zero must not drag the mean.
        let r = computeResilience(withJunk, ON)
        XCTAssertEqual(6, r!.nights)
        XCTAssertEqual("steady", r!.band)
    }

    func testResilienceClampsTheScoreToZeroHundred() {
        let wild = computeResilience(rdNights([1, 200, 3, 180, 2, 190, 4]), ON)
        XCTAssertTrue(wild!.score >= 0)
        let flat = computeResilience(rdNights([50, 50, 50, 50, 50, 50, 50]), ON)
        XCTAssertEqual(100, flat!.score) // zero variation
    }

    // --- promotedMetricFor (web twin: schedule.ts) -----------------------------------------
    // The legacy `other:<name>` → first-class metric fold readiness/resilience depend on.
    // Mirrors android TwinLogicTest.kt — keep the eight names identical.

    func testPromotedMetricForFoldsLegacyCustomNames() {
        XCTAssertEqual("hrv", promotedMetricFor("hrv"))
        XCTAssertEqual("hrv", promotedMetricFor("hrv_rmssd"))
        XCTAssertEqual("hrv_sdnn", promotedMetricFor("hrv_sdnn"))
        XCTAssertEqual("resting_heart_rate", promotedMetricFor("resting_heart_rate"))
        XCTAssertEqual("vo2max", promotedMetricFor("vo2max"))
        XCTAssertEqual("vo2max", promotedMetricFor("vo2_max"))
        XCTAssertEqual("calories_burned", promotedMetricFor("calories_burned"))
        XCTAssertEqual("active_calories", promotedMetricFor("active_calories"))
        XCTAssertEqual("hrv", promotedMetricFor(" HRV ")) // case/space tolerant
        XCTAssertNil(promotedMetricFor("hydration")) // genuinely custom, left alone
        XCTAssertNil(promotedMetricFor(nil))
    }

    // --- grain routing (web twin: rollup.ts, android ui/Rollup.kt) -------------------------
    // The thresholds decide what the user is SHOWN (readings vs bucket means), so they must be
    // identical on all three clients — pin the boundaries, not just the middles.

    func testGrainForSpanPicksResolutionByVisibleSpan() {
        XCTAssertEqual(Grain.raw, grainForSpan(1))
        XCTAssertEqual(Grain.raw, grainForSpan(rawMaxDays)) // 14 — still reading level
        XCTAssertEqual(Grain.hour, grainForSpan(rawMaxDays + 1)) // 15
        XCTAssertEqual(Grain.hour, grainForSpan(hourMaxDays)) // 90 — ~2160 exact buckets
        XCTAssertEqual(Grain.day, grainForSpan(hourMaxDays + 1)) // 91
        XCTAssertEqual(Grain.day, grainForSpan(365))
        XCTAssertEqual(Grain.day, grainForSpan(10_000)) // "All"
        // The query-param spelling the backend accepts.
        XCTAssertEqual("hour", Grain.hour.rawValue)
        XCTAssertEqual("day", Grain.day.rawValue)
        // The server's own per-request bound (`Settings.rollup_max_days`) — a wider span 422s.
        XCTAssertEqual(3660, bucketMaxDays)
        XCTAssertEqual(30, rawAnalyticsDays)
        XCTAssertEqual(90, rawTirDays)
    }

    // A raw window the server refuses (422 raw_window_too_large) is charted from
    // buckets instead. TWIN vectors: web rollup.test.ts "raw-window refusal" ↔ Android
    // RawRefusalTwinTest.kt ↔ tests/test_hub_grain.py.
    func testRawWindowRefusalRoutesToBuckets() {
        let refusal = ApiError.http(
            status: 422,
            body: #"{"detail":{"code":"raw_window_too_large","message":"Choose a shorter date range or use hourly or daily views to show this data.","max_readings":100000}}"#,
            contentType: "application/json"
        )
        XCTAssertTrue(isRawWindowRefusal(refusal))
        XCTAssertFalse(isRawWindowRefusal(ApiError.http(status: 422, body: #"{"detail":{"code":"measurement_summary_too_large"}}"#)))
        XCTAssertFalse(isRawWindowRefusal(ApiError.http(status: 503, body: #"{"detail":{"code":"raw_window_too_large"}}"#)))
        XCTAssertFalse(isRawWindowRefusal(ApiError.http(status: 422, body: #"{"detail":[{"type":"missing"}]}"#)))
        XCTAssertFalse(isRawWindowRefusal(URLError(.notConnectedToInternet)))
        XCTAssertFalse(isRawWindowRefusal(nil))
        XCTAssertEqual(Grain.hour, grainAfterRawRefusal(1))
        XCTAssertEqual(Grain.hour, grainAfterRawRefusal(rawMaxDays))
        XCTAssertEqual(Grain.hour, grainAfterRawRefusal(hourMaxDays))
        XCTAssertEqual(Grain.day, grainAfterRawRefusal(hourMaxDays + 1))
        XCTAssertEqual(rawRefusedReason, "raw-too-large")
        XCTAssertEqual(rawRefusedNote(.hour), "Too many readings to chart individually — showing hourly summaries.")
        XCTAssertEqual(rawRefusedNote(.day), "Too many readings to chart individually — showing daily summaries.")
    }

    // Review MAJOR: only the ACTIVE series' own raw read decides a refusal;
    // the all-metric index's refusal (a dense OTHER metric) only means the series is read alone
    // where a raw chart needs it. Same vectors as Android RawRefusalTwinTest.kt.
    func testARefusedIndexNeedsTheSeriesOwnRawReadOnlyWhereRawIsCharted() {
        XCTAssertTrue(needsSeriesRawRead(true, .raw, bucketsUsable: false))
        XCTAssertTrue(needsSeriesRawRead(true, .hour, bucketsUsable: false))
        XCTAssertFalse(needsSeriesRawRead(true, .hour, bucketsUsable: true))
        XCTAssertFalse(needsSeriesRawRead(false, .raw, bucketsUsable: false))
    }

    func testGrainForRangeRoutesTheSharedPresets() {
        let now = "2026-08-12"
        XCTAssertEqual(Grain.raw, grainForRange(TimeRangeSel(preset: "7d"), today: now))
        XCTAssertEqual(Grain.raw, grainForRange(TimeRangeSel(preset: "14d"), today: now))
        XCTAssertEqual(Grain.hour, grainForRange(TimeRangeSel(preset: "30d"), today: now))
        XCTAssertEqual(Grain.hour, grainForRange(TimeRangeSel(preset: "90d"), today: now))
        XCTAssertEqual(Grain.day, grainForRange(TimeRangeSel(preset: "1y"), today: now))
        // An unbounded "All" window routes to daily buckets, never to raw.
        XCTAssertEqual(Grain.day, grainForRange(TimeRangeSel(preset: "all"), today: now))
        // A custom range routes by its own span, not by being custom.
        XCTAssertEqual(
            Grain.raw,
            grainForRange(
                TimeRangeSel(preset: "custom", start: "2026-08-01", end: "2026-08-10"), today: now
            )
        )
        XCTAssertEqual(
            Grain.hour,
            grainForRange(
                TimeRangeSel(preset: "custom", start: "2026-06-01", end: "2026-08-10"), today: now
            )
        )
        XCTAssertEqual(
            Grain.day,
            grainForRange(
                TimeRangeSel(preset: "custom", start: "2020-01-01", end: "2026-08-10"), today: now
            )
        )
    }

    func testGrainLabelsAndNounsNeverCallBucketsReadings() {
        // These strings ARE the honesty contract: they tell the user a line is bucket means.
        XCTAssertEqual("daily mean, shaded daily range", grainLabel(.day))
        XCTAssertEqual("hourly mean, shaded hourly range", grainLabel(.hour))
        XCTAssertEqual("", grainLabel(.raw))
        // "82 readings" is a lie for a bucketed series — it is 82 days (the call site pluralises).
        XCTAssertEqual("day", grainNoun(.day))
        XCTAssertEqual("hour", grainNoun(.hour))
        XCTAssertEqual("daily", grainAdjective(.day))
        XCTAssertEqual("hourly", grainAdjective(.hour))
        XCTAssertEqual("", grainAdjective(.raw))
    }

    func testCanRenderBucketsOnlyWithCompleteSettledCoverage() {
        XCTAssertFalse(canRenderBuckets(nil)) // no envelope (offline / failed fetch)
        XCTAssertFalse(canRenderBuckets(RollupCoverage(complete: false)))
        XCTAssertFalse(canRenderBuckets(RollupCoverage(complete: true, rebuilding: true)))
        XCTAssertTrue(canRenderBuckets(RollupCoverage(complete: true)))
        // Truncated history is still renderable — the caller must SAY it is truncated.
        XCTAssertTrue(canRenderBuckets(RollupCoverage(complete: true, truncated: true)))
    }

    func testClampWindowStartKeepsTheWindowsEnd() {
        let end = "2026-08-10"
        // A window inside the bound is untouched; a wider one keeps its END; the all-time
        // sentinel (no start) lands exactly on the server's per-request bound.
        XCTAssertEqual("2026-07-20", clampWindowStart("2026-07-20", end, 30))
        XCTAssertEqual("2026-07-11", clampWindowStart("2020-01-01", end, 30))
        XCTAssertEqual(
            LocalDate.parse(end)!.minusDays(bucketMaxDays).description,
            clampWindowStart(nil, end, bucketMaxDays)
        )
    }

    /// One rollup bucket, the shape `/measurements/daily` serves.
    private func rollupBucket() -> MeasurementDailyOut {
        MeasurementDailyOut(
            member_id: "m1", metric_type: "blood_glucose", day: "2026-08-10",
            grain: "day", hour: -1, count: 96, mean: 6.5, min: 3.9, max: 12.4,
            first: 5.1, last: 6.0, total: 624.0, unit: "mmol/L"
        )
    }

    func testBucketToPointCarriesTheExactExtremesAndItsOwnTimestamp() throws {
        let day = rollupBucket()
        let p = try XCTUnwrap(bucketToPoint(day))
        XCTAssertEqual(6.5, p.value, accuracy: eps)
        // The bucket's unit rides along — a null unit would silently re-read as the metric default.
        XCTAssertEqual("mmol/L", p.unit)
        // A day bucket is stamped at midday; an hour bucket at its own UTC hour.
        XCTAssertEqual("2026-08-10T12:00:00Z", p.measured_at)
        var hour7 = day
        hour7.grain = "hour"
        hour7.hour = 7
        XCTAssertEqual("2026-08-10T07:00:00Z", (try XCTUnwrap(bucketToPoint(hour7))).measured_at)
        var hour0 = day
        hour0.grain = "hour"
        hour0.hour = 0
        XCTAssertEqual("2026-08-10T00:00:00Z", (try XCTUnwrap(bucketToPoint(hour0))).measured_at)
        // Each bucket has its own id (a day AND its hours can be in flight).
        XCTAssertNotEqual((try XCTUnwrap(bucketToPoint(day))).id, (try XCTUnwrap(bucketToPoint(hour7))).id)
        // The exact extremes travel as the chart's shaded band.
        let band = bucketToBand(day)!
        XCTAssertEqual(3.9, band.min, accuracy: eps)
        XCTAssertEqual(12.4, band.max, accuracy: eps)
        // A cumulative metric plots the bucket's exact SUM, with no band (a total has no spread).
        var steps = day
        steps.metric_type = "steps"
        steps.mean = 420.0
        steps.total = 10_500.0
        XCTAssertEqual(10_500.0, (try XCTUnwrap(bucketToPoint(steps, cumulative: true))).value, accuracy: eps)
        XCTAssertNil(bucketToBand(steps, cumulative: true))
        // A blood-pressure bucket pairs with the diastolic MEAN of the SAME bucket.
        var bp = day
        bp.metric_type = "blood_pressure"
        bp.value2_mean = 78.0
        XCTAssertEqual(78.0, (try XCTUnwrap(bucketToPoint(bp))).value2!, accuracy: eps)
    }

    /// Twin: android `bucket_weighted_mean_averages_readings_not_bucket_means`,
    /// web `bucketWeightedMean` cases in rollup.test.ts.
    func testBucketWeightedMeanAveragesReadingsNotBucketMeans() {
        func bucket(_ day: String, _ count: Int, _ mean: Double) -> MeasurementDailyOut {
            MeasurementDailyOut(
                member_id: "m1", metric_type: "blood_glucose", day: day, grain: "day", hour: -1,
                count: count, mean: mean, min: mean, max: mean, first: mean, last: mean,
                total: Double(count) * mean, unit: "mmol/L"
            )
        }
        let days = [
            bucket("2026-08-06", 288, 5.0),
            bucket("2026-08-07", 288, 5.0),
            bucket("2026-08-08", 288, 5.0),
            bucket("2026-08-09", 288, 5.0),
            bucket("2026-08-10", 3, 15.0),
        ]
        XCTAssertEqual(5805.0 / 1155.0, bucketWeightedMean(days)!, accuracy: eps)
        // What it must NOT report: a 3-reading day weighted like a 288-reading day.
        XCTAssertEqual(7.0, days.compactMap { $0.mean }.reduce(0, +) / 5.0, accuracy: eps)
        // Equal counts collapse to the plain mean; nothing to weight a reading-less window by.
        XCTAssertEqual(
            6.0,
            bucketWeightedMean([bucket("2026-08-09", 96, 5.0), bucket("2026-08-10", 96, 7.0)])!,
            accuracy: eps
        )
        XCTAssertNil(bucketWeightedMean([]))
        XCTAssertNil(bucketWeightedMean([bucket("2026-08-10", 0, 0.0)]))
    }

    // --- sparse series ----
    // TWIN: web rollup.test.ts / timeRange.test.ts / analytics.test.ts / schedule.test.ts and
    // android TwinLogicTest.kt pin these SAME vectors, so a one-reading series opens on the same
    // window, promotes at the same count and says the same thing on every platform.

    /// Buckets holding these reading counts (the only field the promotion rule reads).
    private func countedBuckets(_ counts: [Int]) -> [MeasurementDailyOut] {
        counts.map { c in
            MeasurementDailyOut(
                member_id: "m1", metric_type: "other", day: "2026-08-10", grain: "day", hour: -1,
                count: c, mean: 4.0, min: 4.0, max: 4.0, first: 4.0, last: 4.0,
                total: 4.0 * Double(c)
            )
        }
    }

    func testSparseThresholdsMatchTheTwins() {
        XCTAssertEqual(5, sparseReadings)
        // Equal to the raw fetch's max_points cap, so a promoted payload is never decimated.
        XCTAssertEqual(1000, rawPromoteMaxReadings)
    }

    func testBucketReadingCountSumsEachBucketsOwnCount() {
        XCTAssertEqual(0, bucketReadingCount([]))
        XCTAssertEqual(292, bucketReadingCount(countedBuckets([1, 288, 3])))
    }

    func testShouldPromoteToRawOnlyForANonEmptyWindowOfAtMostAThousandReadings() {
        XCTAssertTrue(shouldPromoteToRaw(countedBuckets([1])))
        XCTAssertTrue(shouldPromoteToRaw(countedBuckets([600, 400])))
        XCTAssertFalse(shouldPromoteToRaw(countedBuckets([600, 401])))
        // An empty window is empty either way — no second request.
        XCTAssertFalse(shouldPromoteToRaw(countedBuckets([])))
        XCTAssertFalse(shouldPromoteToRaw(countedBuckets([0])))
    }

    func testSparseNudgeSpeaksOnlyForAKnownSmallTotal() {
        // nil = the total is not known exactly — "3 so far" over a 400-reading history is a lie.
        XCTAssertNil(sparseNudge(nil))
        XCTAssertNil(sparseNudge(0))
        XCTAssertEqual("1 reading so far · log another to start a trend", sparseNudge(1))
        XCTAssertEqual("3 readings so far · statistics and patterns appear at 5", sparseNudge(3))
        XCTAssertEqual("4 readings so far · statistics and patterns appear at 5", sparseNudge(4))
        XCTAssertNil(sparseNudge(5))
    }

    private let fitNow: Int64 = 1_790_424_000_000 // 2026-09-26T12:00:00Z
    private let fitDay: Int64 = 86_400_000

    private func fitAt(_ ageDays: Double?, floor: String = "14d") -> String {
        autoFitPreset(ageDays.map { fitNow - Int64($0 * Double(fitDay)) }, now: fitNow, floor: floor)
    }

    func testAutoFitPresetOpensTheNarrowestWindowHoldingTheNewestReading() {
        XCTAssertEqual("14d", fitAt(0))
        XCTAssertEqual("14d", fitAt(13))
        XCTAssertEqual("30d", fitAt(13.5))
        XCTAssertEqual("30d", fitAt(29))
        // The regression: one mood reading 32 days old opened a 14-day window onto nothing.
        XCTAssertEqual("90d", fitAt(32))
        XCTAssertEqual("90d", fitAt(89))
        XCTAssertEqual("1y", fitAt(90))
        XCTAssertEqual("1y", fitAt(364))
        XCTAssertEqual("all", fitAt(365))
        XCTAssertEqual("all", fitAt(4000))
        XCTAssertEqual("14d", fitAt(nil)) // nothing known — keep the default
        // Never narrows below the default, even for a reading a minute old.
        XCTAssertEqual("14d", autoFitPreset(fitNow - 60_000, now: fitNow))
    }

    func testAutoFitPresetStartsFromThePlatformsOwnDefaultWindow() {
        // iOS (like Android) opens at 90D, so auto-fit only ever widens THAT.
        XCTAssertEqual("90d", fitAt(nil, floor: "90d"))
        XCTAssertEqual("90d", fitAt(0, floor: "90d"))
        XCTAssertEqual("90d", fitAt(32, floor: "90d"))
        XCTAssertEqual("1y", fitAt(90, floor: "90d"))
        XCTAssertEqual("all", fitAt(365, floor: "90d"))
    }

    func testWindowPhraseAndShowWindowLabelNameTheWindows() {
        XCTAssertEqual("in the last 7 days", windowPhrase(TimeRangeSel(preset: "7d")))
        XCTAssertEqual("in the last 14 days", windowPhrase(TimeRangeSel(preset: "14d")))
        XCTAssertEqual("in the last year", windowPhrase(TimeRangeSel(preset: "1y")))
        XCTAssertEqual(
            "in this date range",
            windowPhrase(TimeRangeSel(preset: "custom", start: "2026-01-01", end: "2026-02-01"))
        )
        XCTAssertEqual("on record", windowPhrase(TimeRangeSel(preset: "all")))
        XCTAssertEqual("Show 30 days", showWindowLabel("30d"))
        XCTAssertEqual("Show 90 days", showWindowLabel("90d"))
        XCTAssertEqual("Show 1 year", showWindowLabel("1y"))
        XCTAssertEqual("Show all", showWindowLabel("all"))
    }

    private func inrReading(_ day: Int, _ value: Double) -> MeasurementOut {
        MeasurementOut(
            id: "inr\(day)", member_id: "p1", metric_type: "inr",
            measured_at: "2026-01-0\(day + 1)T12:00:00Z", value: value, source: "home_test"
        )
    }

    func testAnalyticsTierHidesBelowTwoTrimsBelowFiveShowsAllFromFive() {
        XCTAssertEqual(AnalyticsTier.hidden, analyticsTier(0))
        XCTAssertEqual(AnalyticsTier.hidden, analyticsTier(1))
        XCTAssertEqual(AnalyticsTier.sparse, analyticsTier(2))
        XCTAssertEqual(AnalyticsTier.sparse, analyticsTier(4))
        XCTAssertEqual(AnalyticsTier.full, analyticsTier(5))
    }

    func testAnalyticsTierCountCountsReadingsPreferringTheServersCount() {
        let three = analyzeSeries([inrReading(0, 2.5), inrReading(1, 2.6), inrReading(2, 2.7)], false)
        XCTAssertEqual(3, analyticsTierCount(three))
        XCTAssertEqual(40, analyticsTierCount(three, 40))
        XCTAssertEqual(0, analyticsTierCount(nil))
    }

    func testThePanelHeaderStatesTheTrueReadingCount() {
        // Under a chart reading "n = 4032 (showing 1000)", the panel said "1000 readings".
        // The screen's true count (the summary's n) wins; buckets and day totals keep their nouns.
        let six = (0..<6).map { inrReading($0, 2.0 + Double($0) * 0.1) }
        let raw = analyzeSeries(six, false)!
        XCTAssertEqual("4032 readings", analyticsCountLine(raw, .raw, false, 4032))
        XCTAssertEqual("6 readings", analyticsCountLine(raw, .raw, false, nil))
        XCTAssertEqual("6 days", analyticsCountLine(raw, .day, false, 4032))
        XCTAssertEqual("6 hours", analyticsCountLine(raw, .hour, false, nil))
        let water = six.map { r -> MeasurementOut in
            var w = r
            w.metric_type = "other"
            w.custom_metric = "water"
            return w
        }
        XCTAssertEqual("6 days", analyticsCountLine(analyzeSeries(water, true)!, .raw, true, 40))
    }

    func testAnalyticsTierCountCountsDaysForACumulativeMetric() {
        // Five water readings minutes apart are ONE day of data (the minutes keep them on one
        // local day in every zone).
        let sameDay = (0..<5).map { i in
            MeasurementOut(
                id: "w\(i)", member_id: "p1", metric_type: "other",
                measured_at: "2026-01-01T12:0\(i):00Z", value: 250.0, source: "manual",
                custom_metric: "water"
            )
        }
        let stats = analyzeSeries(sameDay, true)
        XCTAssertEqual(1, analyticsTierCount(stats, 5))
        XCTAssertEqual(AnalyticsTier.hidden, analyticsTier(analyticsTierCount(stats, 5)))
    }

    func testSparseStatsHintSaysWhatUnlocksTheRestInTheUnitTheTierCounts() {
        XCTAssertEqual(
            "Median, spread and patterns appear once there are 5 readings in this window.",
            sparseStatsHint(false)
        )
        XCTAssertEqual(
            "Spread and patterns appear once there are 5 days in this window.",
            sparseStatsHint(true)
        )
    }

    // --- Outlier-robust display. Twin: web lib/analytics.test.ts / Android
    // TwinLogicTest.kt — the same vectors on all three.

    func testExtremeFenceConstantsMatchTheWebTwin() {
        XCTAssertEqual(3.0, extremeIqrK)
        XCTAssertEqual(0.05, extremeSpreadFloor)
    }

    func testFencesFromQuartilesPutsTheFencesThreeSpreadsOutsideTheBox() {
        XCTAssertEqual(40.0, fencesFromQuartiles(64, 72, 68)?.low)
        XCTAssertEqual(96.0, fencesFromQuartiles(64, 72, 68)?.high)
        XCTAssertEqual(44.0, fencesFromQuartiles(68, 76, 72)?.low)
        XCTAssertEqual(100.0, fencesFromQuartiles(68, 76, 72)?.high)
        // The spread is floored at 5% of the median so a flat box doesn't flag noise.
        let flat = fencesFromQuartiles(82, 82, 82)!
        XCTAssertEqual(69.7, flat.low, accuracy: eps)
        XCTAssertEqual(94.3, flat.high, accuracy: eps)
        // No spread at all: no fences.
        XCTAssertNil(fencesFromQuartiles(0, 0, 0))
    }

    func testExtremeReadingsMatchTheWebVectors() {
        // A: a typo far above the rest, averaged without it.
        let a = extremeReadings([82.0, 82.4, 82.6, 83.0, 260])!
        XCTAssertEqual(70.01, a.low, accuracy: eps)
        XCTAssertEqual(95.39, a.high, accuracy: eps)
        XCTAssertEqual([0, 1], [a.below, a.above])
        XCTAssertEqual(82.5, a.fencedMean, accuracy: eps)
        XCTAssertEqual([82.0, 83.0], [a.typicalMin, a.typicalMax])
        // Order-independent.
        XCTAssertEqual(a, extremeReadings([260, 83.0, 82.0, 82.6, 82.4]))
        // B: an ordinary series has nothing extreme.
        XCTAssertNil(extremeReadings([82.0, 82.4, 82.6, 83.0, 84.0]))
        // C: fewer than five readings are never judged.
        XCTAssertNil(extremeReadings([82.5, 260]))
        XCTAssertNil(extremeReadings([82, 82.4, 82.6, 260]))
        // D: a zero-spread, zero-median series has no fences.
        XCTAssertNil(extremeReadings([0, 0, 0, 0, 7]))
        // E: a flat series still flags a far-off reading.
        let e = extremeReadings([82, 82, 82, 82, 260])!
        XCTAssertEqual(69.7, e.low, accuracy: eps)
        XCTAssertEqual(94.3, e.high, accuracy: eps)
        XCTAssertEqual(1, e.above)
        XCTAssertEqual(82.0, e.fencedMean, accuracy: eps)
        XCTAssertEqual([82.0, 82.0], [e.typicalMin, e.typicalMax])
        // F: a reading far BELOW the rest (stones typed as kg).
        let f = extremeReadings([82.1, 82.3, 82.5, 82.8, 83.0, 13.0])!
        XCTAssertEqual(69.79, f.low, accuracy: eps)
        XCTAssertEqual(95.085, f.high, accuracy: eps)
        XCTAssertEqual([1, 0], [f.below, f.above])
        XCTAssertEqual(82.54, f.fencedMean, accuracy: eps)
        XCTAssertEqual([82.1, 83.0], [f.typicalMin, f.typicalMax])
        // G: several extremes.
        let g = extremeReadings([60, 62, 64, 66, 68, 70, 72, 200, 210])!
        XCTAssertEqual([40.0, 96.0], [g.low, g.high])
        XCTAssertEqual(2, g.above)
        XCTAssertEqual(66.0, g.fencedMean, accuracy: eps)
        XCTAssertEqual([60.0, 72.0], [g.typicalMin, g.typicalMax])
        // H: a reading exactly on a fence is an inlier.
        XCTAssertNil(extremeReadings([10, 10, 10, 10, 11.5]))
        let h = extremeReadings([10, 10, 10, 10, 11.6])!
        XCTAssertEqual(11.5, h.high, accuracy: eps)
        XCTAssertEqual(1, h.above)
        XCTAssertEqual(10.0, h.fencedMean, accuracy: eps)
    }

    func testExtremeReadingsFenceEachBloodPressureSeriesOnItsOwn() {
        let sys = extremeReadings([118, 120, 122, 125, 240])!
        XCTAssertEqual(101.7, sys.low, accuracy: eps)
        XCTAssertEqual(143.3, sys.high, accuracy: eps)
        XCTAssertEqual(1, sys.above)
        XCTAssertEqual(121.25, sys.fencedMean, accuracy: eps)
        // Pooled with the diastolic values, the systolic typo hides.
        XCTAssertNil(extremeReadings([118, 120, 122, 125, 240, 78, 80, 79, 81, 82]))
    }

    func testExtremeAverageNoteAndOffAxisCaptionCopyIsIdentical() {
        XCTAssertEqual(
            "1 extreme reading pulls this average up. Without it: 82.5 kg.",
            extremeAverageNote(0, 1, true, "82.5 kg")
        )
        XCTAssertEqual(
            "2 extreme readings pull this average up. Without them: 66 bpm.",
            extremeAverageNote(0, 2, true, "66 bpm")
        )
        XCTAssertEqual(
            "1 extreme reading pulls this average down. Without it: 82.5 kg.",
            extremeAverageNote(1, 0, false, "82.5 kg")
        )
        XCTAssertEqual("Focused on usual readings: 1 reading above the axis", offAxisCaption(1, 0))
        XCTAssertEqual("Focused on usual readings: 2 readings above and 1 below the axis", offAxisCaption(2, 1))
        XCTAssertEqual("Focused on usual readings: 1 reading below the axis", offAxisCaption(0, 1))
        XCTAssertEqual("Focused on usual readings: 3 points above the axis", offAxisCaption(3, 0, "point"))
    }

    // The chart half of C4 — "Focus on usual readings". Web inlines it in MeasurementChart's chart
    // memo (its component tests use these series); Android `usualReadingsFit` pins the same cases.

    func testTheUsualReadingsFitKeepsEveryReadingCountable() {
        // A typo far above the rest: the axis fits 82–83 (+10 %) and counts the 260 off it.
        let w = usualReadingsFit([82.0, 82.4, 82.6, 83.0, 260], [], [])!
        XCTAssertEqual(81.9, w.lo, accuracy: eps)
        XCTAssertEqual(83.1, w.hi, accuracy: eps)
        XCTAssertEqual([1, 0], [w.above, w.below])
        // A typo far below (stones typed as kg) counts too.
        let s = usualReadingsFit([82.0, 82.4, 82.6, 83.0, 13], [], [])!
        XCTAssertEqual([0, 1], [s.above, s.below])
        // Fenced PER SERIES — pooled, BP's two bimodal series would hide the systolic typo. The
        // clean diastolic series keeps its raw values, and both bands stay on the axis.
        let bp = usualReadingsFit([118, 120, 122, 125, 240], [78, 80, 79, 81, 82], [90, 120, 60, 80])!
        XCTAssertEqual(53.5, bp.lo, accuracy: eps)
        XCTAssertEqual(131.5, bp.hi, accuracy: eps)
        XCTAssertEqual(1, bp.above)
        // A reading counts ONCE, even with both its values off the axis.
        let both = usualReadingsFit([118, 120, 122, 125, 240], [78, 80, 79, 81, 160], [])!
        XCTAssertEqual([1, 0], [both.above, both.below])
        // Nothing to offer: no extreme reading, too few readings to judge, or an extreme reading
        // the reference band already keeps on the fitted axis.
        XCTAssertNil(usualReadingsFit([82.0, 82.4, 82.6, 83.0, 83.5], [], []))
        XCTAssertNil(usualReadingsFit([82.0, 82.4, 82.6, 260], [], []))
        XCTAssertNil(usualReadingsFit([60, 61, 62, 63, 95], [], [60, 100]))
    }

    // --- seriesAxisTitle (twin: android ui/Metrics.kt; web builds it inline) ------------------

    func testSeriesAxisTitleNamesTheSeriesAndOnlyARealUnit() {
        // A unitless custom series used to chart with NO Y-axis title.
        XCTAssertEqual("Mood", seriesAxisTitle("other:mood", nil))
        // An empty unit string (the API allows one) must not render "Mood ()".
        XCTAssertEqual("Mood", seriesAxisTitle("other:mood", ""))
        XCTAssertEqual("Weight (kg)", seriesAxisTitle("weight", "kg"))
        XCTAssertEqual("HRV (ms)", seriesAxisTitle("other:hrv", "ms"))
    }

    // --- isCumulativeMetric (twin: web schedule.ts, android ui/Metrics.kt) ------------------

    func testASelfRatedEnergyLevelIsAScoreNotADailyTally() {
        // Regression: bare "energy" matched, so the check-in card's 0–10 energy rating was
        // summed into daily-total bars.
        XCTAssertFalse(isCumulativeMetric("other", "energy"))
        XCTAssertFalse(isCumulativeMetric("other", "Energy level"))
        XCTAssertFalse(isCumulativeMetric("other", "morning energy"))
        XCTAssertFalse(isCumulativeMetric("other", "Mood score"))
    }

    func testQualifiedEnergyNamesAndOtherTalliesAreStillCumulative() {
        XCTAssertTrue(isCumulativeMetric("other", "Active energy"))
        XCTAssertTrue(isCumulativeMetric("other", "active_energy"))
        XCTAssertTrue(isCumulativeMetric("other", "total-energy"))
        XCTAssertTrue(isCumulativeMetric("other", "Basal energy"))
        XCTAssertTrue(isCumulativeMetric("other", "Resting energy"))
        XCTAssertTrue(isCumulativeMetric("other", "Energy burned"))
        XCTAssertTrue(isCumulativeMetric("other", "energy_expended"))
        XCTAssertTrue(isCumulativeMetric("other", "Calories burned"))
        XCTAssertTrue(isCumulativeMetric("other", "Active minutes"))
        XCTAssertTrue(isCumulativeMetric("steps", nil))
        XCTAssertFalse(isCumulativeMetric("other", nil))
        XCTAssertFalse(isCumulativeMetric("weight", nil))
    }

    // MARK: - food provenance (twin: web nutrition.ts, Android ui/Nutrients.kt)

    private func foodEntry(_ calories: Double, _ source: String) -> FoodEntryOut {
        var e = FoodEntryOut(
            id: "e",
            member_id: "m",
            logged_on: "2026-08-24",
            meal: "lunch",
            name: "Food",
            nutrients: Nutrients(calories: calories)
        )
        e.source = source
        return e
    }

    func testOnlyTheTwoEstimateSourcesAreApproximate() {
        XCTAssertTrue(isApprox("text_estimate"))
        XCTAssertTrue(isApprox("photo_estimate"))
        for s in ["manual", "catalog", "barcode", "preset", nil, "nonsense"] {
            XCTAssertFalse(isApprox(s))
        }
    }

    // Twin of web nutrition.test.ts / Android TwinLogicTest "Open Food Facts attribution".
    func testOpenFoodFactsAttributionShowsOnlyWithAnOffProductOnScreen() {
        XCTAssertTrue(showsOffAttribution(["usda", "off"]))
        XCTAssertFalse(showsOffAttribution(["seed", "custom", nil]))
        XCTAssertFalse(showsOffAttribution([]))
        XCTAssertEqual("Product data from Open Food Facts (ODbL)", OFF_ATTRIBUTION)
    }

    func testFoodSourceLabelsMatchTheWebTwin() {
        XCTAssertEqual("Approximate — estimated from a photo", foodSourceLabel("photo_estimate"))
        XCTAssertEqual(
            "Approximate — estimated, re-logged",
            foodSourceLabel("photo_estimate", hasPhoto: false)
        )
        XCTAssertEqual(
            "Approximate — estimated from a description",
            foodSourceLabel("text_estimate")
        )
        XCTAssertEqual("Barcode scan", foodSourceLabel("barcode"))
        XCTAssertEqual("Typed in", foodSourceLabel(nil))
    }

    func testEstimatedShareIsWeightedByCaloriesNotRowCount() {
        let entries = [
            foodEntry(300, "photo_estimate"),
            foodEntry(100, "manual"),
            foodEntry(100, "catalog"),
        ]
        // 300 of 500 kcal are estimated — 60%, even though only 1 of 3 rows is.
        XCTAssertEqual(0.6, estimatedShare(entries), accuracy: 1e-9)
        XCTAssertEqual(
            "~60% of these calories are estimated",
            estimatedShareLine(estimatedShare(entries))
        )
    }

    func testEstimatedShareIsZeroForAnEmptyOrCalorieFreeDay() {
        XCTAssertEqual(0, estimatedShare([]), accuracy: 1e-9)
        XCTAssertEqual(0, estimatedShare([foodEntry(0, "photo_estimate")]), accuracy: 1e-9)
    }

    func testTheEstimatedShareLineSaysNothingBelowTheFloor() {
        XCTAssertEqual("", estimatedShareLine(0.04))
        XCTAssertEqual(
            "~5% of these calories are estimated",
            estimatedShareLine(ESTIMATED_SHARE_FLOOR)
        )
    }

    // --- Feature route guard (web twin: RequireFlag in lib/featureFlags.tsx; Android
    // NavGraphBuilder.appComposable in ui/AppRoot.kt; iOS RequireFlag in App/RouteBuilder.swift)

    /// The six features that ship OFF by default behind a seeded operator flag — the ones the
    /// route guard wraps on every client. Mirrors `defaultOffFeatures` in TwinLogicTest.kt.
    private let defaultOffFeatures = [
        "year_review", "genetics", "insurance", "screening", "travel", "treatments",
    ]

    /// `Me` is decoded rather than constructed: its defaulted fields use property wrappers
    /// (`@DefaultEmptyList` etc.), so JSON is the stable way to build one in a test.
    private func session(flags: [String: Bool] = [:], hidden: [String] = []) throws -> Session {
        let hiddenJSON = hidden.map { "\"\($0)\"" }.joined(separator: ",")
        let json = """
        {"id":"u1","email":"a@example.com","display_name":"A","hidden_features":[\(hiddenJSON)]}
        """
        let me = try JSONDecoder().decode(Me.self, from: Data(json.utf8))
        return Session(me: me, activeFamilyId: "f1", selfMemberId: nil, featureFlags: flags, flagResolution: .resolved)
    }

    func testEveryDefaultOffFeatureNamesItselfOnTheFeatureOffPage() {
        // FeatureOffPage resolves its title from <label> from this registry; a key missing here
        // would silently degrade to "This page".
        for key in defaultOffFeatures {
            XCTAssertNotNil(HIDEABLE_FEATURES.first { $0.key == key }, key)
        }
    }

    func testTheRouteGuardFlagCompositionMatchesTheWebTwin() throws {
        for key in defaultOffFeatures {
            // Missing/loading values deny; registered defaults come from the server.
            XCTAssertFalse(try session().flag(key), key)
            XCTAssertTrue(try session(flags: [key: true]).flag(key), key)
            // Operator switched it off ⇒ OFF, whatever the user prefers (guard redirects home).
            XCTAssertFalse(try session(flags: [key: false]).flag(key), key)
            XCTAssertFalse(try session(flags: [key: false], hidden: [key]).flag(key), key)
            // The user hid it themselves ⇒ OFF (guard shows FeatureOffPage).
            XCTAssertFalse(try session(flags: [key: true], hidden: [key]).flag(key), key)
        }
    }

    // --- Help center vs. switched-off features (web twin: FLAG_BY_ROUTE + isRouteEnabled in
    // pages/HelpCenter.tsx over the shared useArticleVisible(); Android: flagByRoute in
    // ui/AppRoot.kt + HelpScreen's isRouteEnabled)

    func testOnlyArticlesAboutAFlagGatedFeatureCarryAnAppRoute() {
        var tagged: [String: String] = [:]
        for article in HELP_ARTICLES {
            if let route = article.appRoute { tagged[article.slug] = route }
        }
        XCTAssertEqual(
            [
                "email-in": HelpRoutes.INBOX,
                "genetics": HelpRoutes.GENETICS,
                "screening-planner": HelpRoutes.SCREENING,
                "treatment-cycles": HelpRoutes.TREATMENTS,
                "insurance-wallet": HelpRoutes.INSURANCE,
                "year-in-review": HelpRoutes.YEAR_REVIEW,
            ],
            tagged
        )
    }

    func testEveryTaggedHelpRouteResolvesThroughTheNavDerivedFlagMap() {
        // App/Navigation.swift derives `flagByRoute` from `navGroups` so there's no second
        // route -> flag map; an article tagged with a route the nav doesn't gate would silently
        // never hide.
        XCTAssertEqual("genetics", flagByRoute[HelpRoutes.GENETICS])
        XCTAssertEqual("screening", flagByRoute[HelpRoutes.SCREENING])
        XCTAssertEqual("treatments", flagByRoute[HelpRoutes.TREATMENTS])
        XCTAssertEqual("insurance", flagByRoute[HelpRoutes.INSURANCE])
        XCTAssertEqual("year_review", flagByRoute[HelpRoutes.YEAR_REVIEW])
        for article in HELP_ARTICLES {
            guard let route = article.appRoute else { continue }
            XCTAssertNotNil(flagByRoute[route], article.slug)
        }
    }

    func testTheHelpCenterHidesArticlesAboutASwitchedOffFeature() {
        // The one predicate the screen filters EVERY consumption point with (category lists +
        // counts, search hits, prev/next siblings, opening by slug).
        let genetics = HELP_ARTICLES.first { $0.slug == "genetics" }!
        XCTAssertTrue(helpArticleVisible(genetics) { _ in true })
        XCTAssertFalse(helpArticleVisible(genetics) { $0 != HelpRoutes.GENETICS })
        // An article with no appRoute is general guidance — shown whatever is switched off.
        let welcome = HELP_ARTICLES.first { $0.slug == "welcome" }!
        XCTAssertTrue(helpArticleVisible(welcome) { _ in false })
    }

    func testTheGuardTellsAnOperatorSwitchOffApartFromASelfHiddenPage() throws {
        // The two branches are read separately by the guard — operator-off redirects SILENTLY,
        // self-hidden shows the named panel. Same split as web RequireFlag.
        let operatorOff = try session(flags: ["genetics": false])
        XCTAssertFalse(operatorOff.featureFlags["genetics"] ?? true)
        XCTAssertFalse(operatorOff.me.hidden_features.contains("genetics"))

        let selfHidden = try session(hidden: ["genetics"])
        XCTAssertTrue(selfHidden.featureFlags["genetics"] ?? true)
        XCTAssertTrue(selfHidden.me.hidden_features.contains("genetics"))
    }

    // MARK: - cycle engine (twin: web/src/lib/cycle.ts + cycleEngine.test.ts)
    // Spotting is not a period start; a late period is NAMED, never rolled forward; ovulation is
    // CONFIRMED from what was observed (BBT/LH) in preference to the forecast; the fertile window
    // closes a day after ovulation; postpartum and ovulation-suppressing contraception each
    // suspend part of the forecast. Keep these cases identical on all three clients.

    private func cycleFlow(_ on: String, _ flow: String?) -> CycleLogOut {
        CycleLogOut(id: on, member_id: "m", logged_on: on, flow: flow)
    }

    private func cycleSignal(_ on: String, bbt: Double? = nil, lh: String? = nil) -> CycleLogOut {
        CycleLogOut(id: on, member_id: "m", logged_on: on, flow: nil, bbt: bbt, lh_test: lh)
    }

    private func cyclePeriod(_ start: String, _ length: Int = 5) -> [CycleLogOut] {
        (0..<length).map { cycleFlow(addDaysIso(start, $0), "medium") }
    }

    /// A textbook biphasic chart: ~36.3 through the follicular phase, stepping to ~36.7.
    private func biphasic(_ start: String, _ shiftOn: Int) -> [CycleLogOut] {
        (0..<20).map { cycleSignal(addDaysIso(start, $0), bbt: $0 >= shiftOn ? 36.72 : 36.31) }
    }

    func testSpottingIsNotAPeriodStart() {
        let logs = cyclePeriod("2026-01-01")
            + [cycleFlow("2026-01-15", "spotting")] // ovulation spotting
            + cyclePeriod("2026-01-29")
        XCTAssertEqual(["2026-01-01", "2026-01-29"], detectPeriodStarts(logs))
    }

    func testSpottingThatOpensARealFlowStillStartsThePeriod() {
        let logs = [cycleFlow("2026-01-01", "spotting")] + cyclePeriod("2026-01-02", 4)
        XCTAssertEqual(["2026-01-01"], detectPeriodStarts(logs))
    }

    func testMidCycleSpottingKeepsTheAverageHonest() {
        let logs = cyclePeriod("2026-01-01")
            + [cycleFlow("2026-01-14", "spotting")]
            + cyclePeriod("2026-01-29")
            + [cycleFlow("2026-02-11", "spotting")]
            + cyclePeriod("2026-02-26")
        let s = analyzeCycles(logs, "2026-03-01")
        XCTAssertEqual(2, s.completedCycles)
        XCTAssertEqual(28, s.avgCycleLength)
        XCTAssertEqual("regular", s.regularity)
    }

    func testALatePeriodIsNamedNotRolledForward() {
        // 28-day cycles, last period 2026-03-01 → next expected 2026-03-29.
        let logs = cyclePeriod("2026-01-04") + cyclePeriod("2026-02-01") + cyclePeriod("2026-03-01")
        let s = analyzeCycles(logs, "2026-04-05")
        XCTAssertEqual("LATE", s.phase.name)
        XCTAssertEqual(7, s.daysLate)
        // The prediction stays put instead of silently advancing a whole cycle.
        XCTAssertEqual("2026-03-29", s.nextPeriod)
    }

    func testNotLateWhileStillInsideTheConfidenceWindow() {
        let logs = cyclePeriod("2026-01-04") + cyclePeriod("2026-02-01") + cyclePeriod("2026-03-01")
        let s = analyzeCycles(logs, "2026-03-30")
        XCTAssertNotEqual("LATE", s.phase.name)
        XCTAssertNil(s.daysLate)
    }

    func testOvulationIsConfirmedTheDayBeforeASustainedTemperatureRise() {
        let logs = cyclePeriod("2026-01-01") + biphasic("2026-01-06", 9)
        let s = analyzeCycles(logs, "2026-01-26")
        // The shift shows on 2026-01-15; ovulation is the day before it.
        XCTAssertEqual("2026-01-14", s.ovulationConfirmed)
        XCTAssertEqual("bbt", s.ovulationSource)
        // The observed day wins over the forecast-derived estimate.
        XCTAssertEqual("2026-01-14", s.ovulation)
    }

    func testOvulationIsConfirmedFromAPositiveLhTestWhenTemperaturesAreAbsent() {
        let logs = cyclePeriod("2026-01-01") + [cycleSignal("2026-01-13", lh: "positive")]
        let s = analyzeCycles(logs, "2026-01-20")
        XCTAssertEqual("2026-01-14", s.ovulationConfirmed)
        XCTAssertEqual("lh", s.ovulationSource)
    }

    func testNoOvulationConfirmationWhenNeitherSignalIsPresent() {
        let s = analyzeCycles(cyclePeriod("2026-01-01"), "2026-01-20")
        XCTAssertNil(s.ovulationConfirmed)
        XCTAssertNil(s.ovulationSource)
        // …and the forecast-derived estimate still stands.
        XCTAssertEqual("2026-01-15", s.ovulation)
    }

    func testBbtNoiseInsideOnePhaseDoesNotConfirmOvulation() {
        let flat = (0..<18).map {
            cycleSignal(addDaysIso("2026-01-06", $0), bbt: 36.3 + Double($0 % 2) * 0.05)
        }
        let s = analyzeCycles(cyclePeriod("2026-01-01") + flat, "2026-01-26")
        XCTAssertNil(s.ovulationConfirmed)
    }

    func testTheFertileWindowExtendsOneDayPastOvulation() {
        let s = analyzeCycles(cyclePeriod("2026-01-01"), "2026-01-05")
        // 28-day default → next period 2026-01-29, ovulation 2026-01-15.
        XCTAssertEqual("2026-01-15", s.ovulation)
        XCTAssertEqual("2026-01-10", s.fertileWindow?.0)
        XCTAssertEqual("2026-01-16", s.fertileWindow?.1)
    }

    func testPostpartumDoesNotRollAStalePrePregnancyPeriodForward() {
        let s = analyzeCycles(cyclePeriod("2026-01-01"), "2026-11-20", CycleOptions(postpartum: true))
        XCTAssertEqual("POSTPARTUM", s.phase.name)
        XCTAssertNil(s.nextPeriod)
        XCTAssertTrue(s.fertileWindow == nil)
        XCTAssertNil(s.currentCycleDay)
    }

    func testPostpartumLiftsOnceAPeriodIsLoggedAfterTheBirth() {
        let logs = cyclePeriod("2026-01-01") + cyclePeriod("2026-11-01")
        let s = analyzeCycles(
            logs,
            "2026-11-20",
            CycleOptions(postpartum: true, postpartumSince: "2026-10-01")
        )
        XCTAssertNotEqual("POSTPARTUM", s.phase.name)
        XCTAssertEqual("2026-11-01", s.lastPeriodStart)
    }

    func testOvulationSuppressingContraceptionHidesTheFertileWindow() {
        let logs = cyclePeriod("2026-01-01") + cyclePeriod("2026-01-29")
        let s = analyzeCycles(logs, "2026-02-05", CycleOptions(suppressesOvulation: true))
        XCTAssertNil(s.ovulation)
        XCTAssertTrue(s.fertileWindow == nil)
        XCTAssertNil(s.ovulationConfirmed)
        XCTAssertNil(s.ovulationSource)
        // Periods are still predicted — the pill has a withdrawal bleed worth expecting.
        XCTAssertEqual("2026-02-26", s.nextPeriod)
        XCTAssertNotEqual("FERTILE", s.phase.name)
    }

    // cycleOptionsFor: twin of cycleEngine.test.ts, same cases.
    func testCycleOptionsSuppressTheFertileWindowForOvulationSuppressingContraception() {
        let pref = CyclePreferenceOut(member_id: "m", expected_cycle_length: 30, expected_period_length: 4,
                                      suppresses_ovulation: true)
        let opts = cycleOptionsFor([], pref)
        XCTAssertTrue(opts.suppressesOvulation)
        XCTAssertFalse(opts.pregnant || opts.postpartum)
        XCTAssertEqual(30, opts.expectedCycleLength)
        XCTAssertEqual(4, opts.expectedPeriodLength)
        XCTAssertTrue(analyzeCycles(cyclePeriod("2026-01-01"), "2026-01-12", opts).fertileWindow == nil)
    }

    func testCycleOptionsPauseAfterTheMostRecentBirthUntilAPeriodFollowsIt() {
        func birth(_ on: String) -> PregnancyOut {
            PregnancyOut(id: on, member_id: "m", started_on: "2020-01-01", active: false, ended_on: on)
        }
        let opts = cycleOptionsFor([birth("2023-02-01"), birth("2026-10-01")], nil)
        XCTAssertTrue(opts.postpartum)
        XCTAssertEqual("2026-10-01", opts.postpartumSince)
        let before = cyclePeriod("2026-01-01")
        XCTAssertEqual("POSTPARTUM", analyzeCycles(before, "2026-11-20", opts).phase.name)
        XCTAssertNotEqual("POSTPARTUM", analyzeCycles(before + cyclePeriod("2026-11-01"), "2026-11-20", opts).phase.name)
        let again = PregnancyOut(id: "now", member_id: "m", started_on: "2026-11-01", active: true)
        let next = cycleOptionsFor([birth("2026-10-01"), again], nil)
        XCTAssertTrue(next.pregnant && !next.postpartum)
    }

    // MARK: - pregnancy (twin: web/src/lib/pregnancy.ts + pregnancy.test.ts)

    private func preg(
        due_date: String? = nil,
        last_period_date: String? = nil,
        active: Bool? = true,
        ended_on: String? = nil
    ) -> PregnancyOut {
        PregnancyOut(
            id: "pg1",
            member_id: "m1",
            due_date: due_date,
            last_period_date: last_period_date,
            started_on: "2026-01-01",
            active: active,
            ended_on: ended_on
        )
    }

    private func pregLog(
        _ kind: String,
        _ started_at: String,
        ended_at: String? = nil,
        count: Int? = nil
    ) -> PregnancyLogOut {
        PregnancyLogOut(
            id: "\(kind)-\(started_at)",
            member_id: "m1",
            pregnancy_id: "pg1",
            kind: kind,
            started_at: started_at,
            ended_at: ended_at,
            count: count
        )
    }

    func testDueDateAndLmpDateDeriveEachOther() {
        XCTAssertEqual(280, GESTATION_DAYS)
        XCTAssertEqual(
            "2026-09-01",
            dueDate(preg(due_date: "2026-09-01", last_period_date: "2026-01-01"))
        )
        XCTAssertEqual("2026-10-08", dueDate(preg(last_period_date: "2026-01-01")))
        XCTAssertNil(dueDate(preg()))
        XCTAssertEqual(
            "2026-01-01",
            lmpDate(preg(due_date: "2026-09-01", last_period_date: "2026-01-01"))
        )
        XCTAssertEqual("2026-01-01", lmpDate(preg(due_date: "2026-10-08")))
        XCTAssertNil(lmpDate(preg()))
    }

    func testGestationalAgeWeeksDaysTrimesterAndCountdown() {
        XCTAssertNil(gestationalAge(preg(), "2026-05-01"))
        // LMP 2026-01-01, today 2026-01-15 → 14 days = 2 weeks 0 days, trimester 1.
        let g = gestationalAge(preg(last_period_date: "2026-01-01"), "2026-01-15")!
        XCTAssertEqual(14, g.totalDays)
        XCTAssertEqual(2, g.weeks)
        XCTAssertEqual(0, g.days)
        XCTAssertEqual(1, g.trimester)
        XCTAssertEqual(266, g.daysUntilDue) // EDD 2026-10-08
        XCTAssertEqual(14.0 / 280.0, g.progress, accuracy: eps)
        // Remainder days into the current week.
        let r = gestationalAge(preg(last_period_date: "2026-01-01"), "2026-01-11")!
        XCTAssertEqual(1, r.weeks)
        XCTAssertEqual(3, r.days)
    }

    func testGestationalAgeTrimesterBoundariesAndClamps() {
        let lmp = "2026-01-01"
        // 14 weeks (98 days) → 2nd; 13w6d → still 1st; 28 weeks (196 days) → 3rd.
        let t2 = gestationalAge(preg(last_period_date: lmp), "2026-04-09")!
        XCTAssertEqual(14, t2.weeks)
        XCTAssertEqual(2, t2.trimester)
        let t1 = gestationalAge(preg(last_period_date: lmp), "2026-04-08")!
        XCTAssertEqual(13, t1.weeks)
        XCTAssertEqual(1, t1.trimester)
        let t3 = gestationalAge(preg(last_period_date: lmp), "2026-07-16")!
        XCTAssertEqual(28, t3.weeks)
        XCTAssertEqual(3, t3.trimester)
        // Today before the LMP clamps to zero; past term clamps progress to 1.
        let before = gestationalAge(preg(last_period_date: "2026-06-01"), "2026-01-01")!
        XCTAssertEqual(0, before.totalDays)
        XCTAssertEqual(0, before.weeks)
        XCTAssertEqual(0.0, before.progress, accuracy: eps)
        XCTAssertEqual(
            1.0,
            gestationalAge(preg(last_period_date: lmp), "2026-10-28")!.progress,
            accuracy: eps
        )
        // Past the due date → negative countdown.
        XCTAssertEqual(-10, gestationalAge(preg(due_date: "2026-01-10"), "2026-01-20")!.daysUntilDue)
    }

    func testGestationalAgeStopsAtEndedOnForAnInactivePregnancy() {
        let ended = gestationalAge(
            preg(last_period_date: "2026-01-01", active: false, ended_on: "2026-01-15"),
            "2026-12-01"
        )!
        XCTAssertEqual(14, ended.totalDays)
        // Inactive with no ended_on falls back to today.
        let open = gestationalAge(preg(last_period_date: "2026-01-01", active: false), "2026-01-15")!
        XCTAssertEqual(14, open.totalDays)
    }

    func testWeekInfoSpansFourToFortyAndClamps() {
        XCTAssertNil(weekInfo(3)) // before the first tracked week
        let w20 = weekInfo(20)!
        XCTAssertEqual(20, w20.week)
        XCTAssertEqual("banana", w20.size)
        XCTAssertEqual(300, w20.weightG)
        let w45 = weekInfo(45)!
        XCTAssertEqual(40, w45.week) // clamped to the last tracked week
        XCTAssertEqual("small pumpkin", w45.size)
        let w4 = weekInfo(4)!
        XCTAssertEqual(4, w4.week)
        XCTAssertNil(w4.weightG)
        XCTAssertEqual(4, WEEKS.first!.week)
        XCTAssertEqual(40, WEEKS.last!.week)
        XCTAssertEqual("First trimester", TRIMESTER_LABEL[1])
        XCTAssertEqual("Second trimester", TRIMESTER_LABEL[2])
        XCTAssertEqual("Third trimester", TRIMESTER_LABEL[3])
    }

    func testKickStatsUsesTheNewestSession() {
        let none = kickStats([pregLog("contraction", "2026-01-01T00:00:00Z")])
        XCTAssertEqual(0, none.sessions)
        XCTAssertNil(none.lastCount)
        XCTAssertNil(none.lastDurationMin)
        // Logs arrive newest-first, so the head is the last session.
        let s = kickStats([
            pregLog(
                "kick_session", "2026-01-02T10:00:00Z",
                ended_at: "2026-01-02T10:30:00Z", count: 10
            ),
            pregLog("kick_session", "2026-01-01T00:00:00Z", count: 5),
        ])
        XCTAssertEqual(2, s.sessions)
        XCTAssertEqual(10, s.lastCount)
        XCTAssertEqual(30, s.lastDurationMin)
        // No ended_at → no duration.
        let open = kickStats([pregLog("kick_session", "2026-01-01T00:00:00Z", count: 3)])
        XCTAssertEqual(1, open.sessions)
        XCTAssertEqual(3, open.lastCount)
        XCTAssertNil(open.lastDurationMin)
    }

    func testContractionStatsAveragesDurationAndInterval() {
        let empty = contractionStats([pregLog("kick_session", "2026-01-01T00:00:00Z")])
        XCTAssertEqual(0, empty.count)
        XCTAssertNil(empty.avgDurationSec)
        XCTAssertNil(empty.avgIntervalMin)
        // Three contractions 5 min apart, each 60 s long.
        let s = contractionStats([
            pregLog("contraction", "2026-01-01T00:00:00Z", ended_at: "2026-01-01T00:01:00Z"),
            pregLog("contraction", "2026-01-01T00:05:00Z", ended_at: "2026-01-01T00:06:00Z"),
            pregLog("contraction", "2026-01-01T00:10:00Z", ended_at: "2026-01-01T00:11:00Z"),
        ])
        XCTAssertEqual(3, s.count)
        XCTAssertEqual(60, s.avgDurationSec)
        XCTAssertEqual(5.0, s.avgIntervalMin!, accuracy: eps)
    }

    func testContractionStatsExcludesAnythingOlderThanTwoHours() {
        let s = contractionStats([
            pregLog("contraction", "2026-01-01T00:00:00Z", ended_at: "2026-01-01T00:01:00Z"),
            pregLog("contraction", "2026-01-01T10:00:00Z", ended_at: "2026-01-01T10:01:00Z"),
            pregLog("contraction", "2026-01-01T10:05:00Z", ended_at: "2026-01-01T10:06:00Z"),
        ])
        XCTAssertEqual(2, s.count) // the 00:00 one is > 2h before the latest
        XCTAssertEqual(5.0, s.avgIntervalMin!, accuracy: eps)
    }

    func testContractionStatsRoundsTheIntervalToOneDecimal() {
        let single = contractionStats([pregLog("contraction", "2026-01-01T00:00:00Z")])
        XCTAssertEqual(1, single.count)
        XCTAssertNil(single.avgIntervalMin)
        XCTAssertNil(single.avgDurationSec)
        // Intervals of 5 and 6 minutes → avg 5.5.
        let s = contractionStats([
            pregLog("contraction", "2026-01-01T00:00:00Z"),
            pregLog("contraction", "2026-01-01T00:05:00Z"),
            pregLog("contraction", "2026-01-01T00:11:00Z"),
        ])
        XCTAssertEqual(5.5, s.avgIntervalMin!, accuracy: eps)
        XCTAssertNil(s.avgDurationSec) // no ended_at anywhere
    }

    // --- assessments: item-level risk flags ------------
    // TWIN of web `src/lib/questionnaires.test.ts`, Android `TwinLogicTest.kt` and the
    // backend's own tests. If one of these moves on a single client, the twin has drifted.

    private func freqOptions() -> [QuestionnaireOptionOut] {
        [
            QuestionnaireOptionOut(label: "Not at all", value: 0),
            QuestionnaireOptionOut(label: "Several days", value: 1),
            QuestionnaireOptionOut(label: "More than half the days", value: 2),
            QuestionnaireOptionOut(label: "Nearly every day", value: 3),
        ]
    }

    private func phq9Def(
        key: String = "phq9",
        name: String = "Patient Health Questionnaire (PHQ-9)",
        category: String = "mental_health",
        description: String = "A nine-item screen for depression.",
        itemFlags: [QuestionnaireItemFlagOut]? = nil
    ) -> QuestionnaireDefOut {
        var def = QuestionnaireDefOut(
            key: key,
            name: name,
            short_name: key.uppercased(),
            category: category,
            description: description,
            instructions: "Over the last 2 weeks...",
            sex: nil,
            min_age: 12,
            max_age: nil,
            disclaimer: "Screening, not a diagnosis.",
            citation: "Kroenke et al.",
            max_score: 27,
            questions: (1...9).map {
                QuestionnaireQuestionOut(id: "q\($0)", text: "Item \($0)", options: freqOptions())
            },
            bands: [
                QuestionnaireBandOut(min: 0, max: 4, label: "Minimal depression", severity: "none"),
                QuestionnaireBandOut(min: 5, max: 9, label: "Mild depression", severity: "low"),
                QuestionnaireBandOut(min: 20, max: 27, label: "Severe depression", severity: "severe"),
            ]
        )
        def.item_flags = itemFlags ?? [
            QuestionnaireItemFlagOut(
                question_id: "q9",
                min_value: 1,
                severity: "high",
                label: "You mentioned thoughts of self-harm",
                advice: "Please talk to someone today.",
                crisis: true
            ),
        ]
        return def
    }

    func testItemFlagFiresRegardlessOfTotalScore() {
        let def = phq9Def()
        var clean: [String: Int] = [:]
        for i in 1...9 { clean["q\(i)"] = 0 }
        XCTAssertTrue(firedFlags(def, clean).isEmpty)

        // A single item-9 answer of 3 scores 3/27 — the lowest, greenest band.
        var answers = clean
        answers["q9"] = 3
        let fired = firedFlags(def, answers)
        XCTAssertEqual(1, fired.count)
        XCTAssertTrue(fired[0].crisis)
        XCTAssertEqual("high", severityWithFlags("none", fired.map(\.severity)))
    }

    func testItemFlagFiresAtTheBoundaryAndNotBelow() {
        let def = phq9Def()
        var clean: [String: Int] = [:]
        for i in 1...9 { clean["q\(i)"] = 0 }
        var atZero = clean
        atZero["q9"] = 0
        XCTAssertTrue(firedFlags(def, atZero).isEmpty)
        var atOne = clean
        atOne["q9"] = 1
        XCTAssertEqual(1, firedFlags(def, atOne).count)
        // Mid-form, before q9 is reached: no premature crisis callout.
        XCTAssertTrue(firedFlags(def, ["q1": 3, "q2": 3]).isEmpty)
    }

    func testSeverityWithFlagsRaisesButNeverLowers() {
        XCTAssertEqual("high", severityWithFlags("none", ["high"]))
        XCTAssertEqual("high", severityWithFlags("low", ["high"]))
        XCTAssertEqual("severe", severityWithFlags("severe", ["high"]))
        XCTAssertEqual("none", severityWithFlags("none", []))
        XCTAssertNil(severityWithFlags(nil, []))
        XCTAssertEqual("high", severityWithFlags(nil, ["high"]))
        // The ladder itself, ordered exactly as the backend, web and Android spell it.
        XCTAssertEqual(
            ["none": 0, "low": 1, "moderate": 2, "high": 3, "severe": 4],
            SEVERITY_RANK
        )
    }

    func testCrisisResourcesTriggerRule() {
        XCTAssertTrue(needsCrisisResources(anyCrisisFlag: true, bandSeverity: "none"))
        XCTAssertTrue(needsCrisisResources(anyCrisisFlag: false, bandSeverity: "severe"))
        XCTAssertFalse(needsCrisisResources(anyCrisisFlag: false, bandSeverity: "high"))
        XCTAssertFalse(needsCrisisResources(anyCrisisFlag: false, bandSeverity: nil))
    }

    // --- assessments: picker grouping + filtering ----------------------------------

    func testPickerGroupsInTheCuratedOrder() {
        let defs = [
            phq9Def(key: "ess", name: "Example Symptom Score (ESS)", category: "urology"),
            phq9Def(key: "auditc", name: "Alcohol Use Screen (AUDIT-C)", category: "substance_use", description: "risky drinking"),
            phq9Def(),
        ]
        XCTAssertEqual(
            ["mental_health", "substance_use", "urology"],
            groupByCategory(defs).map(\.0)
        )
    }

    // TWIN: web screening.test.ts, Android ScreeningStateTest — the IBD reviews.
    func testIbdReviewsAreConditionOnlyAndMatchTheWebCatalog() {
        let ibd = SCREENINGS.filter { ["ibd_surveillance_colonoscopy", "bone_density_scan"].contains($0.key) }
        XCTAssertEqual(["ibd_surveillance_colonoscopy", "bone_density_scan"], ibd.map(\.key))
        XCTAssertEqual(["IBD surveillance colonoscopy", "Bone density scan (DEXA)"], ibd.map(\.label))
        XCTAssertEqual([3, 0], ibd.map(\.intervalYears))
        XCTAssertEqual(
            [["colonoscopy", "chromoendoscopy", "ibd surveillance"], ["dexa", "dxa", "bone density"]],
            ibd.map(\.aliases)
        )
        XCTAssertTrue(ibd.allSatisfy(\.conditionOnly))
        XCTAssertFalse(GENERAL_SCREENINGS.contains { $0.key == "bone_density_scan" })
    }

    func testEveryCatalogCategoryHasALabel() {
        for category in [
            "mental_health", "substance_use", "urology", "cognition",
            "function", "falls", "respiratory", "digestive", "risk", "fitness",
        ] {
            XCTAssertNotNil(CATEGORY_LABELS[category], category)
        }
        // An unknown category still renders a section header rather than a blank one.
        XCTAssertEqual("Something new", categoryLabel("something_new"))
    }

    func testPickerFiltersOnNameShortNameAndDescription() {
        let defs = [
            phq9Def(),
            phq9Def(key: "auditc", name: "Alcohol Use Screen (AUDIT-C)", category: "substance_use", description: "A screen for risky drinking."),
        ]
        XCTAssertEqual(["auditc"], filterQuestionnaires(defs, "alc").map(\.key))
        XCTAssertEqual(["auditc"], filterQuestionnaires(defs, "risky drinking").map(\.key))
        XCTAssertEqual(2, filterQuestionnaires(defs, "  ").count)
        XCTAssertTrue(filterQuestionnaires(defs, "zzz").isEmpty)
    }

    // --- regimen overlay (web twin: regimenOverlay.ts, android ui/RegimenOverlay.kt) ------
    // The SAME vectors and the same numbers as regimenOverlay.test.ts and TwinLogicTest.kt.

    private func lisinopril(
        id: String = "s1",
        name: String = "Lisinopril",
        kind: String = "medication",
        frequency: String = "daily",
        active: Bool = true,
        startedOn: String? = "2026-01-10",
        endedOn: String? = nil,
        dose: Double? = 10,
        doseUnit: String? = "mg",
        priv: Bool = false,
        spans: [SupplementSpanOut]? = [SupplementSpanOut(started_on: "2026-01-10", ended_on: nil)],
        schedule: DoseScheduleDto? = nil
    ) -> SupplementOut {
        var s = SupplementOut(id: id, member_id: "m1", name: name)
        s.kind = kind
        s.frequency = frequency
        s.active = active
        s.started_on = startedOn
        s.ended_on = endedOn
        s.dose = dose
        s.dose_unit = doseUnit
        s.exclude_from_processing = priv
        s.spans = spans
        s.schedule = schedule
        return s
    }

    private func intake(_ supplementId: String, _ day: String) -> SupplementIntakeOut {
        SupplementIntakeOut(
            id: "i-\(supplementId)-\(day)",
            supplement_id: supplementId,
            member_id: "m1",
            taken_on: day
        )
    }

    private var overlayWindow: RegimenWindow {
        RegimenWindow(startMs: dayCell("2026-01-01"), endMs: dayCell("2026-12-31"))
    }

    private var overlayNow: Int64 { dayCell("2026-08-25") }

    func testRegimenOverlayWeeklyItemGetsPerDayCells() {
        // The overlay reads expectedDoses(scheduleOf(s)) — a Monday-only medication has a dose
        // day every Monday and a NEUTRAL day otherwise. 2026-01-12 and 2026-01-19 are Mondays;
        // only the first has a dose. A dose on a non-dose day (the 14th) is full, never a miss.
        let monOnly = lisinopril(schedule: DoseScheduleDto(
            pattern: "weekdays",
            weekdays: [0],
            anchor_date: "2026-01-10",
            slots: [DoseSlotDto(time: "08:00")]
        ))
        let lanes = buildRegimenLanes(
            RegimenInput(
                supplements: [monOnly],
                intakes: [intake("s1", "2026-01-12"), intake("s1", "2026-01-14")]
            ),
            RegimenWindow(startMs: dayCell("2026-01-11"), endMs: dayCell("2026-01-20")),
            BuildOptions(nowMs: overlayNow)
        )
        var levels: [String: LaneLevel] = [:]
        for cell in lanes[0].days! { levels[isoDay(cell.day)] = cell.level }
        XCTAssertEqual(10, levels.count)
        XCTAssertEqual(LaneLevel.full, levels["2026-01-12"])
        XCTAssertEqual(LaneLevel.incomplete, levels["2026-01-19"])
        XCTAssertEqual(LaneLevel.full, levels["2026-01-14"])
        for d in ["2026-01-11", "2026-01-13", "2026-01-15", "2026-01-16", "2026-01-17", "2026-01-18", "2026-01-20"] {
            XCTAssertEqual(LaneLevel.off, levels[d], d)
        }

        // A legacy weekly row (no stored schedule) is anchored on its start day — 2026-01-10,
        // a Saturday — so it gets cells too, instead of the old 1/7-per-day nothing.
        let legacy = buildRegimenLanes(
            RegimenInput(supplements: [lisinopril(frequency: "weekly")]),
            RegimenWindow(startMs: dayCell("2026-01-10"), endMs: dayCell("2026-01-17")),
            BuildOptions(nowMs: overlayNow)
        )
        XCTAssertEqual(
            [LaneLevel.incomplete] + Array(repeating: LaneLevel.off, count: 6) + [LaneLevel.incomplete],
            legacy[0].days!.map { $0.level }
        )
    }

    func testAsNeededHasNoCells() {
        // Nothing to be adherent to — legacy frequency or a stored as-needed schedule alike.
        let lanes = buildRegimenLanes(
            RegimenInput(supplements: [
                lisinopril(id: "p", frequency: "as_needed"),
                lisinopril(id: "q", schedule: DoseScheduleDto(pattern: "as_needed")),
            ]),
            overlayWindow,
            BuildOptions(nowMs: overlayNow)
        )
        XCTAssertEqual(2, lanes.count)
        XCTAssertTrue(lanes.allSatisfy { $0.days == nil })
    }

    func testDayCellAnchorsAtNoonUTC() {
        // UTC has no DST — which is exactly why it is the key.
        for d in ["2026-03-28", "2026-03-29", "2026-03-30", "2026-10-25"] {
            XCTAssertEqual(d, isoDay(dayCell(d)))
        }
    }

    func testOverlayLabelsALaneWithItsDose() {
        let lanes = buildRegimenLanes(
            RegimenInput(supplements: [lisinopril()]),
            overlayWindow,
            BuildOptions(nowMs: overlayNow)
        )
        XCTAssertEqual(1, lanes.count)
        XCTAssertEqual("sup:s1", lanes[0].id)
        XCTAssertEqual("Lisinopril 10 mg", lanes[0].label)
        XCTAssertEqual(LaneKind.medication, lanes[0].kind)
        XCTAssertFalse(lanes[0].approximate)
    }

    func testOverlayKeepsAStopThenRestartAsTwoSpans() {
        let restarted = lisinopril(spans: [
            SupplementSpanOut(started_on: "2026-01-10", ended_on: "2026-03-15"),
            SupplementSpanOut(started_on: "2026-08-01", ended_on: nil),
        ])
        let lanes = buildRegimenLanes(
            RegimenInput(supplements: [restarted]),
            overlayWindow,
            BuildOptions(nowMs: overlayNow)
        )
        XCTAssertEqual(2, lanes[0].spans.count)
        XCTAssertEqual(dayCell("2026-03-15"), lanes[0].spans[0].end)
        XCTAssertNil(lanes[0].spans[1].end)
    }

    func testOverlayFlagsAnInferredPeriodApproximate() {
        let lanes = buildRegimenLanes(
            RegimenInput(supplements: [lisinopril(spans: nil)]),
            overlayWindow,
            BuildOptions(nowMs: overlayNow)
        )
        XCTAssertEqual(1, lanes[0].spans.count)
        XCTAssertTrue(lanes[0].approximate)
    }

    func testOverlayClosesAnInactiveItemAtItsLastDose() {
        let lanes = buildRegimenLanes(
            RegimenInput(
                supplements: [lisinopril(active: false, endedOn: nil)],
                intakes: [intake("s1", "2026-02-20")]
            ),
            overlayWindow,
            BuildOptions(nowMs: overlayNow)
        )
        XCTAssertEqual(dayCell("2026-02-20"), lanes[0].spans[0].end)
        XCTAssertTrue(lanes[0].approximate)
    }

    func testOverlayExcludesPrivateItemsByDefault() {
        let priv = lisinopril(id: "s2", name: "Estradiol", priv: true)
        XCTAssertEqual(
            0,
            buildRegimenLanes(
                RegimenInput(supplements: [priv]),
                overlayWindow,
                BuildOptions(nowMs: overlayNow)
            ).count
        )
        let shown = buildRegimenLanes(
            RegimenInput(supplements: [priv]),
            overlayWindow,
            BuildOptions(includePrivate: true, nowMs: overlayNow)
        )
        XCTAssertEqual(1, shown.count)
        XCTAssertTrue(shown[0].isPrivate)
    }

    // TWIN: web regimenOverlay.test.ts / Android TwinLogicTest.kt.
    func testOverlayHouseholdRoleNeverPermitsAnotherPersonsPrivateLane() {
        let source = RegimenInput(supplements: [lisinopril(priv: true)])
        for role in ["owner", "admin", "member", "viewer"] {
            for isSelf in [false, true] {
                let lanes = buildRegimenLanes(source, overlayWindow, BuildOptions(includePrivate: isSelf, nowMs: overlayNow))
                XCTAssertEqual(lanes.count, isSelf ? 1 : 0, role)
            }
        }
        // The authorized offline archive deliberately includes private lanes.
        XCTAssertEqual(buildRegimenLanes(source, overlayWindow, BuildOptions(includePrivate: true, nowMs: overlayNow)).count, 1)
    }

    func testOverlayMarksAMissedDayIncompleteAndAMetDayFull() {
        let lanes = buildRegimenLanes(
            RegimenInput(
                supplements: [lisinopril()],
                // 2026-01-11 deliberately missing
                intakes: [intake("s1", "2026-01-10"), intake("s1", "2026-01-12")]
            ),
            RegimenWindow(startMs: dayCell("2026-01-10"), endMs: dayCell("2026-01-12")),
            BuildOptions(nowMs: overlayNow)
        )
        XCTAssertEqual(
            [LaneLevel.full, .incomplete, .full],
            lanes[0].days!.map { $0.level }
        )
    }

    func testOverlayReadsATwiceDailyDayWithOneDoseAsIncomplete() {
        let lanes = buildRegimenLanes(
            RegimenInput(
                supplements: [lisinopril(frequency: "twice_daily")],
                intakes: [intake("s1", "2026-01-10")]
            ),
            RegimenWindow(startMs: dayCell("2026-01-10"), endMs: dayCell("2026-01-10")),
            BuildOptions(nowMs: overlayNow)
        )
        XCTAssertEqual(LaneLevel.incomplete, lanes[0].days![0].level)
    }

    func testOverlayDropsLanesOutsideTheWindow() {
        let old = lisinopril(spans: [
            SupplementSpanOut(started_on: "2020-01-01", ended_on: "2020-06-01"),
        ])
        XCTAssertEqual(
            0,
            buildRegimenLanes(
                RegimenInput(supplements: [old]),
                overlayWindow,
                BuildOptions(nowMs: overlayNow)
            ).count
        )
    }

    func testOverlayCapsLanesMostRecentlyStartedFirst() {
        let many = (0..<8).map { i in
            lisinopril(
                id: "s\(i)",
                name: "Drug \(i)",
                dose: nil,
                doseUnit: nil,
                spans: [SupplementSpanOut(started_on: "2026-0\(i + 1)-01", ended_on: nil)]
            )
        }
        let lanes = buildRegimenLanes(
            RegimenInput(supplements: many),
            overlayWindow,
            BuildOptions(nowMs: overlayNow, cap: 5)
        )
        XCTAssertEqual(5, lanes.count)
        XCTAssertEqual("Drug 7", lanes[0].label)
        XCTAssertEqual("Drug 3", lanes[4].label)
    }

    func testLaneDetailSwitchesToDensityPast92Days() {
        XCTAssertEqual(LaneDetail.dots, laneDetailFor(92))
        XCTAssertEqual(LaneDetail.density, laneDetailFor(93))
    }

    func testLaneAriaLabelNamesLanesAndOmissions() {
        let lanes = buildRegimenLanes(
            RegimenInput(
                supplements: [lisinopril()],
                intakes: [intake("s1", "2026-01-10")]
            ),
            RegimenWindow(startMs: dayCell("2026-01-10"), endMs: dayCell("2026-01-11")),
            BuildOptions(nowMs: overlayNow)
        )
        let label = laneAriaLabel(lanes, hidden: 2)
        XCTAssertTrue(label.contains("Lisinopril 10 mg"))
        XCTAssertTrue(label.contains("1 day missed"))
        XCTAssertTrue(label.contains("2 more not shown"))
        XCTAssertEqual("No regimen overlay", laneAriaLabel([]))
    }

    func testBuiltInMeasurementsRejectMinusInputButCustomMeasurementsRemainSigned() {
        XCTAssertFalse(measurementValueAllowed("weight", "-1"))
        XCTAssertFalse(measurementValueAllowed("blood_pressure", "−1"))
        XCTAssertTrue(measurementValueAllowed("weight", "1.5"))
        XCTAssertTrue(measurementValueAllowed("other", "-1"))
    }

    // --- dose schedule (five-way twin) ------------------------------------------------------
    // TWIN of tests/test_dose_schedule.py, web/src/lib/doseSchedule.test.ts and Android
    // TwinLogicTest.kt. The fixture table is the regimen-schedule spec's, copied
    // verbatim — change all four suites together.

    private let anchorMon = "2026-09-07" // a Monday — the anchor of every fixture row

    private func slot(_ time: String? = nil, _ label: String? = nil) -> DoseSlotDto {
        DoseSlotDto(time: time, label: label)
    }

    private func hours(_ from: Int, _ to: Int) -> [DoseSlotDto] {
        (from...to).map { h in slot((h < 10 ? "0" : "") + "\(h):00") }
    }

    private func sched(
        _ pattern: String,
        _ slots: [DoseSlotDto] = [],
        every: Int = 1,
        weekdays: [Int] = [],
        monthDay: Int? = nil,
        cycleOn: Int? = nil,
        cycleOff: Int? = nil,
        remind: Bool = false
    ) -> DoseScheduleDto {
        DoseScheduleDto(
            pattern: pattern,
            every: every,
            weekdays: weekdays,
            month_day: monthDay,
            cycle_on: cycleOn,
            cycle_off: cycleOff,
            anchor_date: anchorMon,
            slots: slots,
            remind: remind
        )
    }

    private struct DoseFixture {
        let id: String
        let schedule: DoseScheduleDto
        let days: [(String, Bool, Int?)]
        let describe: String
        let frequency: String
    }

    private var doseFixtures: [DoseFixture] {
        [
            DoseFixture(
                id: "F1", schedule: sched("daily", [slot("08:00"), slot("20:00")]),
                days: [("2026-09-07", true, 2), ("2026-09-10", true, 2)],
                describe: "Every day · twice a day · 08:00 and 20:00", frequency: "twice_daily"
            ),
            DoseFixture(
                id: "F2", schedule: sched("weekdays", [slot("08:00")], weekdays: [0, 2, 4]),
                days: [
                    ("2026-09-07", true, 1), ("2026-09-08", false, 0),
                    ("2026-09-09", true, 1), ("2026-09-13", false, 0),
                ],
                describe: "Mon, Wed, Fri · 08:00", frequency: "custom"
            ),
            DoseFixture(
                id: "F3", schedule: sched("weekdays", [slot("08:00", "with_breakfast")], every: 2, weekdays: [0]),
                days: [
                    ("2026-09-07", true, 1), ("2026-09-14", false, 0), ("2026-09-21", true, 1),
                    ("2026-08-31", false, 0), ("2026-08-24", true, 1),
                ],
                describe: "Every 2 weeks on Mon · with breakfast (08:00)", frequency: "custom"
            ),
            DoseFixture(
                id: "F4", schedule: sched("interval", [slot()], every: 3),
                days: [
                    ("2026-09-07", true, 1), ("2026-09-08", false, 0), ("2026-09-10", true, 1),
                    ("2026-09-04", true, 1), ("2026-09-05", false, 0),
                ],
                describe: "Every 3 days · once a day", frequency: "custom"
            ),
            DoseFixture(
                id: "F5", schedule: sched("interval", [slot("22:00", "bedtime")], every: 2),
                days: [("2026-09-08", false, 0), ("2026-09-09", true, 1)],
                describe: "Every other day · at bedtime (22:00)", frequency: "custom"
            ),
            DoseFixture(
                id: "F6", schedule: sched("monthly", [slot("09:00")], every: 2, monthDay: 15),
                days: [
                    ("2026-09-15", true, 1), ("2026-10-15", false, 0), ("2026-11-15", true, 1),
                    ("2026-11-14", false, 0), ("2026-07-15", true, 1), ("2026-08-15", false, 0),
                ],
                describe: "Every 2 months on day 15 · 09:00", frequency: "custom"
            ),
            DoseFixture(
                id: "F7", schedule: sched("monthly", [slot("09:00")], monthDay: 1),
                days: [("2026-10-01", true, 1), ("2026-10-02", false, 0)],
                describe: "Monthly on day 1 · 09:00", frequency: "custom"
            ),
            DoseFixture(
                id: "F8", schedule: sched("cycle", [slot("20:00")], cycleOn: 21, cycleOff: 7),
                days: [
                    ("2026-09-07", true, 1), ("2026-09-27", true, 1), ("2026-09-28", false, 0),
                    ("2026-10-04", false, 0), ("2026-10-05", true, 1), ("2026-09-06", false, 0),
                    ("2026-08-17", true, 1),
                ],
                describe: "21 days on, 7 off · 20:00", frequency: "custom"
            ),
            DoseFixture(
                id: "F9", schedule: sched("as_needed"),
                days: [("2026-09-07", false, nil)],
                describe: "As needed", frequency: "as_needed"
            ),
            DoseFixture(
                id: "F10",
                schedule: sched(
                    "weekdays",
                    [slot("07:30", "before_breakfast"), slot("13:00"), slot(nil, "bedtime")],
                    weekdays: [0, 1, 2, 3, 4]
                ),
                days: [("2026-09-11", true, 3), ("2026-09-12", false, 0)],
                describe: "Weekdays · 3 times a day · before breakfast (07:30), 13:00 and at bedtime",
                frequency: "custom"
            ),
            DoseFixture(
                id: "F11", schedule: sched("weekdays", [slot("08:00")], weekdays: [0, 1, 2, 3, 4, 5, 6]),
                days: [("2026-09-12", true, 1)],
                describe: "Every day · 08:00", frequency: "daily"
            ),
            DoseFixture(
                id: "F12", schedule: sched("weekdays", [slot("10:00")], weekdays: [5, 6]),
                days: [("2026-09-12", true, 1), ("2026-09-11", false, 0)],
                describe: "Weekends · 10:00", frequency: "custom"
            ),
            DoseFixture(
                id: "F13", schedule: sched("daily", SCHEDULE_PRESETS.first(where: { $0.key == "meals" })!.slots),
                days: [("2026-09-07", true, 3)],
                describe: "Every day · 3 times a day · with breakfast (08:00), with lunch (12:30) and with dinner (18:30)",
                frequency: "thrice_daily"
            ),
            DoseFixture(
                id: "F14", schedule: sched("daily", [slot()]),
                days: [("2026-09-07", true, 1)],
                describe: "Every day · once a day", frequency: "daily"
            ),
            DoseFixture(
                id: "F15", schedule: sched("weekdays", [slot("09:00")], weekdays: [3]),
                days: [("2026-09-10", true, 1), ("2026-09-11", false, 0)],
                describe: "Thu · 09:00", frequency: "weekly"
            ),
        ]
    }

    func testDoseScheduleFixtureTableMatchesTheTwins() {
        XCTAssertEqual(15, doseFixtures.count)
        for f in doseFixtures {
            for (iso, doseDay, expected) in f.days {
                XCTAssertEqual(doseDay, isDoseDay(f.schedule, iso), "\(f.id) isDoseDay \(iso)")
                XCTAssertEqual(expected, expectedDoses(f.schedule, iso), "\(f.id) expectedDoses \(iso)")
            }
            XCTAssertEqual(f.describe, describeSchedule(f.schedule, { $0 }), f.id)
            XCTAssertEqual(f.frequency, derivedFrequency(f.schedule), f.id)
        }
    }

    func testDescribeScheduleUsesTheTimeFormatter() {
        let s = sched("daily", [slot("08:00"), slot("20:00", "bedtime")])
        XCTAssertEqual(
            "Every day · twice a day · <08:00> and at bedtime (<20:00>)",
            describeSchedule(s, { "<\($0)>" })
        )
    }

    func testLegacyScheduleRows() {
        let twice = legacySchedule("twice_daily", anchorMon, ["09:00", "21:00"])
        XCTAssertEqual("daily", twice.pattern)
        XCTAssertEqual(["09:00", "21:00"], twice.slots.map { $0.time })
        XCTAssertTrue(twice.remind)
        XCTAssertNil(twice.tz)

        let weekly = legacySchedule("weekly", "2026-09-10", [])
        XCTAssertEqual("weekdays", weekly.pattern)
        XCTAssertEqual([3], weekly.weekdays)
        XCTAssertEqual(1, weekly.every)
        XCTAssertEqual([nil], weekly.slots.map { $0.time })
        XCTAssertFalse(weekly.remind)
        XCTAssertEqual("2026-09-10", weekly.anchor_date)

        let thrice = legacySchedule("thrice_daily", anchorMon, [])
        XCTAssertEqual("daily", thrice.pattern)
        XCTAssertEqual(3, thrice.slots.count)
        XCTAssertFalse(thrice.remind)

        for f in ["as_needed", "bogus"] {
            let s = legacySchedule(f, anchorMon, [])
            XCTAssertEqual("as_needed", s.pattern, f)
            XCTAssertEqual([], s.slots, f)
            XCTAssertFalse(s.remind, f)
            XCTAssertNil(s.tz, f)
        }

        // A legacy twice-daily with ONE reminder time keeps two doses and reminds at the one time.
        let one = legacySchedule("twice_daily", anchorMon, ["09:00"])
        XCTAssertEqual(["09:00", nil], one.slots.map { $0.time })
        XCTAssertTrue(one.remind)
    }

    func testLegacyScheduleKeepsEveryStoredReminderTime() {
        // Max(the frequency's doses, distinct reminder times), so no stored reminder
        // time is lost. Pinned identically in all four twin suites.
        let daily = legacySchedule("daily", anchorMon, ["08:00", "20:00"])
        XCTAssertEqual("daily", daily.pattern)
        XCTAssertEqual(["08:00", "20:00"], daily.slots.map { $0.time })
        XCTAssertTrue(daily.remind)
        XCTAssertEqual("twice_daily", derivedFrequency(daily))

        let weekly = legacySchedule("weekly", "2026-09-10", ["09:00", "21:00"])
        XCTAssertEqual("weekdays", weekly.pattern)
        XCTAssertEqual([3], weekly.weekdays)
        XCTAssertEqual(["09:00", "21:00"], weekly.slots.map { $0.time })
        XCTAssertTrue(weekly.remind)
        XCTAssertEqual("custom", derivedFrequency(weekly))
    }

    func testLegacyScheduleSkipsAStoredTimeThatCannotBeADoseTime() {
        // The old API stored reminder times unvalidated ("9:00" fits the column). One that can't
        // be a dose slot's ("HH:MM", ASCII digits) is skipped, exactly like the server's
        // `legacy_schedule` — the same rows as tests/test_dose_schedule.py
        // test_legacy_schedule_skips_malformed_times, web doseSchedule.test.ts and android.
        var s = legacySchedule("twice_daily", anchorMon, ["9:00", "21:00"])
        XCTAssertEqual(["21:00", nil], s.slots.map { $0.time })
        XCTAssertTrue(s.remind)
        s = legacySchedule("daily", anchorMon, ["9am", "0٨:0٠", "25:00"])
        XCTAssertEqual([nil], s.slots.map { $0.time })
        XCTAssertFalse(s.remind)
        s = legacySchedule("weekly", "2026-09-10", ["9:00"])
        XCTAssertEqual([3], s.weekdays)
        XCTAssertEqual([nil], s.slots.map { $0.time })
        XCTAssertFalse(s.remind)
    }

    func testAScheduleWithoutEveryDecodesAsEveryOne() throws {
        // The server's default, and android's (Gson keeps the Kotlin default). A 0 would read
        // "Every 0 weeks" and flag a valid schedule as out of range.
        func every(_ json: String) throws -> Int {
            try JSONDecoder().decode(DoseScheduleDto.self, from: Data(json.utf8)).every
        }
        XCTAssertEqual(1, try every(#"{"pattern":"weekdays","weekdays":[0]}"#))
        XCTAssertEqual(1, try every(#"{"pattern":"daily","every":null}"#))
        XCTAssertEqual(3, try every(#"{"pattern":"interval","every":3}"#))
    }

    func testEvenlySpacedTimesRows() {
        XCTAssertEqual(["06:00", "14:00", "22:00"], evenlySpacedTimes("06:00", 8, "23:59"))
        XCTAssertEqual(["08:00", "12:00", "16:00", "20:00"], evenlySpacedTimes("08:00", 4, "20:00"))
        XCTAssertEqual(hours(8, 19).map { $0.time }, evenlySpacedTimes("08:00", 1, "23:59"))
    }

    func testSchedulePresetsPatternsAndLabelsMatchTheSpec() {
        XCTAssertEqual(12, MAX_SLOTS)
        XCTAssertEqual(400, CYCLE_REMINDER_CAP)
        XCTAssertEqual(["once", "twice", "thrice", "four", "meals", "bedtime"], SCHEDULE_PRESETS.map { $0.key })
        XCTAssertEqual(
            ["Once a day", "Twice a day", "3 times a day", "4 times a day", "With meals", "At bedtime"],
            SCHEDULE_PRESETS.map { $0.label }
        )
        XCTAssertEqual(
            [
                "08:00",
                "08:00 20:00",
                "08:00 14:00 20:00",
                "08:00 12:00 16:00 20:00",
                "with_breakfast@08:00 with_lunch@12:30 with_dinner@18:30",
                "bedtime@22:00",
            ],
            SCHEDULE_PRESETS.map { p in
                p.slots.map { s in
                    s.label.map { "\($0)@\(s.time ?? "")" } ?? (s.time ?? "")
                }.joined(separator: " ")
            }
        )
        XCTAssertEqual(
            ["daily", "weekdays", "interval", "monthly", "cycle", "as_needed"],
            PATTERN_OPTIONS.map { $0.value }
        )
        XCTAssertEqual(
            ["Every day", "Specific days", "Every few days", "Monthly", "On/off cycle", "As needed"],
            PATTERN_OPTIONS.map { $0.label }
        )
        XCTAssertEqual(
            [
                "wake|On waking|routine|07:00",
                "morning|In the morning|routine|08:00",
                "before_breakfast|Before breakfast|meals|07:30",
                "with_breakfast|With breakfast|meals|08:00",
                "after_breakfast|After breakfast|meals|08:30",
                "noon|At noon|routine|12:00",
                "before_lunch|Before lunch|meals|12:00",
                "with_lunch|With lunch|meals|12:30",
                "after_lunch|After lunch|meals|13:00",
                "afternoon|In the afternoon|routine|15:00",
                "evening|In the evening|routine|18:00",
                "before_dinner|Before dinner|meals|18:00",
                "with_dinner|With dinner|meals|18:30",
                "after_dinner|After dinner|meals|19:00",
                "night|At night|routine|21:00",
                "bedtime|At bedtime|routine|22:00",
            ],
            SLOT_LABELS.map { "\($0.value)|\($0.label)|\($0.group)|\($0.defaultTime)" }
        )
        XCTAssertEqual("With dinner", slotLabelText("with_dinner"))
    }

    func testDefaultScheduleIsDailyAtEightWithoutReminders() {
        let s = defaultSchedule("Europe/London")
        XCTAssertEqual("daily", s.pattern)
        XCTAssertEqual([slot("08:00")], s.slots)
        XCTAssertFalse(s.remind)
        XCTAssertEqual("Europe/London", s.tz)
        XCTAssertNil(scheduleProblem(s))
    }

    // Editor operations O1–O7 (ported 1:1 from the web).

    func testEditorO1SpecificDaysStartsOnTodaysWeekday() {
        let s = setPattern(sched("daily", [slot()]), "weekdays", "2026-09-10")
        XCTAssertEqual("weekdays", s.pattern)
        XCTAssertEqual([3], s.weekdays)
        XCTAssertEqual(1, s.every)
    }

    func testEditorO2MonthlyClampsTheDayTo28() {
        let s = setPattern(sched("daily", [slot("08:00")]), "monthly", "2026-09-30")
        XCTAssertEqual(28, s.month_day)
        XCTAssertEqual("2026-09-30", s.anchor_date)
        XCTAssertEqual(1, s.every)
    }

    func testEditorO3CycleDefaultsTo21On7Off() {
        let s = setPattern(sched("daily", [slot("08:00")]), "cycle", "2026-09-10")
        XCTAssertEqual(21, s.cycle_on)
        XCTAssertEqual(7, s.cycle_off)
        XCTAssertEqual("2026-09-10", s.anchor_date)
        // Fields irrelevant to the new pattern are reset.
        let interval = setPattern(s, "interval", "2026-09-12")
        XCTAssertNil(interval.cycle_on)
        XCTAssertNil(interval.cycle_off)
        XCTAssertEqual(2, interval.every)
        XCTAssertEqual("2026-09-12", interval.anchor_date)
        XCTAssertEqual([], setPattern(sched("weekdays", [slot("08:00")], weekdays: [1]), "daily", "2026-09-12").weekdays)
    }

    func testEditorO4AsNeededThenDailyGetsADefaultTime() {
        let prn = setPattern(sched("daily", [slot("08:00"), slot("20:00")], remind: true), "as_needed", "2026-09-10")
        XCTAssertEqual([], prn.slots)
        XCTAssertFalse(prn.remind)
        XCTAssertEqual([slot("08:00")], setPattern(prn, "daily", "2026-09-10").slots)
    }

    func testEditorO5AddSlotPicksTheNextFreeHour() {
        XCTAssertEqual("21:00", addSlot(sched("daily", [slot("08:00"), slot("20:00")])).slots.last?.time)
        XCTAssertEqual("00:00", addSlot(sched("daily", [slot("23:00")])).slots.last?.time)
        let untimed = addSlot(sched("daily", [slot()]))
        XCTAssertEqual([nil, "08:00"], untimed.slots.map { $0.time })
        XCTAssertNil(untimed.slots.last?.label)
        let full = sched("daily", hours(8, 19))
        XCTAssertEqual(full, addSlot(full)) // no-op at MAX_SLOTS
    }

    // The old rule "a customised time is kept" no longer holds: a chosen label always brings its time.
    func testEditorSetSlotLabelAlwaysBringsTheLabelTime() {
        XCTAssertEqual(
            slot("18:30", "with_dinner"),
            setSlotLabel(sched("daily", [slot()]), 0, "with_dinner").slots[0]
        )
        XCTAssertEqual(
            slot("12:30", "with_lunch"),
            setSlotLabel(sched("daily", [slot("08:00", "with_breakfast")]), 0, "with_lunch").slots[0]
        )
        XCTAssertEqual(
            slot("12:30", "with_lunch"),
            setSlotLabel(sched("daily", [slot("09:15", "with_breakfast")]), 0, "with_lunch").slots[0]
        )
        // Clearing the label never changes the time.
        XCTAssertEqual(
            slot("12:30", nil),
            setSlotLabel(sched("daily", [slot("12:30", "with_lunch")]), 0, nil).slots[0]
        )
    }

    func testEditorO7ScheduleProblemMessages() {
        let eight = [slot("08:00")]
        XCTAssertEqual("Pick at least one day.", scheduleProblem(sched("weekdays", eight)))
        XCTAssertEqual(
            "Each time can only be used once.",
            scheduleProblem(sched("daily", [slot("08:00"), slot("08:00")]))
        )
        XCTAssertEqual(
            "Add a time to every dose to get reminders.",
            scheduleProblem(sched("daily", [slot("08:00"), slot()], remind: true))
        )
        XCTAssertEqual("Repeat every 2 to 366 days.", scheduleProblem(sched("interval", eight, every: 1)))
        XCTAssertEqual("Repeat every 2 to 366 days.", scheduleProblem(sched("interval", eight, every: 367)))
        XCTAssertEqual(
            "Repeat every 1 to 52 weeks.",
            scheduleProblem(sched("weekdays", eight, every: 53, weekdays: [0]))
        )
        XCTAssertEqual("Pick a day from 1 to 28.", scheduleProblem(sched("monthly", eight, monthDay: 29)))
        XCTAssertEqual("Pick a day from 1 to 28.", scheduleProblem(sched("monthly", eight)))
        XCTAssertEqual(
            "Repeat every 1 to 12 months.",
            scheduleProblem(sched("monthly", eight, every: 13, monthDay: 1))
        )
        XCTAssertEqual(
            "Use 1 to 90 days on and off.",
            scheduleProblem(sched("cycle", eight, cycleOn: 91, cycleOff: 7))
        )
        XCTAssertEqual("Use 1 to 90 days on and off.", scheduleProblem(sched("cycle", eight, cycleOn: 21)))
        XCTAssertEqual(
            "Too many reminders for this cycle — use fewer times or turn reminders off.",
            scheduleProblem(sched("cycle", hours(8, 12), cycleOn: 90, cycleOff: 7, remind: true)) // 450 > 400
        )
        XCTAssertNil(scheduleProblem(sched("cycle", hours(8, 12), cycleOn: 80, cycleOff: 7, remind: true))) // 400
        XCTAssertEqual("Add at least one time.", scheduleProblem(sched("daily")))
        XCTAssertNil(scheduleProblem(doseFixtures[0].schedule))
        XCTAssertNil(scheduleProblem(sched("as_needed")))
    }

    func testEditorRemoveSlotRefusesTheLastOne() {
        let one = sched("daily", [slot("08:00")])
        XCTAssertEqual(one, removeSlot(one, 0))
        XCTAssertEqual([slot("20:00")], removeSlot(sched("daily", [slot("08:00"), slot("20:00")]), 0).slots)
    }

    func testEditorToggleWeekdayKeepsDaysSortedAndUnique() {
        let s = toggleWeekday(toggleWeekday(sched("weekdays", [slot("08:00")], weekdays: [3]), 4), 0)
        XCTAssertEqual([0, 3, 4], s.weekdays)
        XCTAssertEqual([0, 4], toggleWeekday(s, 3).weekdays)
    }

    func testEditorSetRemindFillsUntimedSlots() {
        let on = setRemind(sched("daily", [slot("08:00"), slot(nil, "bedtime"), slot()]), true)
        XCTAssertTrue(on.remind)
        // bedtime takes its label default; the unlabelled slot the next free hour from 08:00.
        XCTAssertEqual(["08:00", "22:00", "09:00"], on.slots.map { $0.time })
        let off = setRemind(on, false)
        XCTAssertFalse(off.remind)
        XCTAssertEqual(on.slots, off.slots)
    }

    // The silent collision shift is gone (web/Android carry the same rule).
    func testEditorSetRemindKeepsATakenLabelDefaultAsAVisibleDuplicate() {
        func times(_ slots: DoseSlotDto...) -> [String?] {
            setRemind(sched("daily", slots), true).slots.map { $0.time }
        }
        XCTAssertEqual(["22:00", "22:00"], times(slot("22:00"), slot(nil, "bedtime")))
        XCTAssertEqual(["22:00", "22:00"], times(slot(nil, "bedtime"), slot(nil, "bedtime")))
        // A free default is used as it is; an unlabelled slot still takes a free hour.
        XCTAssertEqual(["08:00", "09:00"], times(slot(nil, "with_breakfast"), slot()))
        let filled = setRemind(sched("daily", [slot("08:00"), slot(nil, "bedtime")]), true)
        XCTAssertEqual(["08:00", "22:00"], filled.slots.map { $0.time })
        XCTAssertNil(scheduleProblem(filled))
        let collided = setRemind(sched("daily", [slot("22:00"), slot(nil, "bedtime")]), true)
        XCTAssertEqual("Each time can only be used once.", scheduleProblem(collided))
    }

    func testEditorApplyPresetAndSetSlotTime() {
        let s = applyPreset(sched("daily", [slot("07:00")], remind: true), "twice")
        XCTAssertEqual(["08:00", "20:00"], s.slots.map { $0.time })
        XCTAssertTrue(s.remind) // remind unchanged
        XCTAssertEqual("09:30", setSlotTime(s, 1, "09:30").slots[1].time)
        XCTAssertNil(setSlotTime(s, 0, nil).slots[0].time)
    }

    func testNormalizeForSaveOrdersSlotsAndResetsIrrelevantFields() {
        let s = normalizeForSave(
            DoseScheduleDto(
                pattern: "weekdays",
                weekdays: [4, 0, 4],
                month_day: 3,
                cycle_on: 2,
                cycle_off: 2,
                slots: [slot(nil, "bedtime"), slot("20:00"), slot("08:00")],
                remind: true
            ),
            "Europe/London"
        )
        XCTAssertEqual([0, 4], s.weekdays)
        XCTAssertEqual(["08:00", "20:00", nil], s.slots.map { $0.time }) // timed ascending, untimed after
        XCTAssertNil(s.month_day)
        XCTAssertNil(s.cycle_on)
        XCTAssertNil(s.cycle_off)
        XCTAssertEqual("Europe/London", s.tz)

        let daily = normalizeForSave(
            DoseScheduleDto(pattern: "daily", every: 5, weekdays: [1], slots: [slot("08:00")]),
            nil
        )
        XCTAssertEqual(1, daily.every)
        XCTAssertEqual([], daily.weekdays)

        let prn = normalizeForSave(
            DoseScheduleDto(pattern: "as_needed", slots: [slot("08:00")], remind: true),
            "UTC"
        )
        XCTAssertEqual([], prn.slots)
        XCTAssertFalse(prn.remind)
    }

    func testScheduleOfFallsBackToTheLegacyFrequency() {
        // A snapshot or server from before the schedule field: derive it from frequency.
        let weekly = scheduleOf(lisinopril(frequency: "weekly", startedOn: "2026-09-10"), "2026-09-26")
        XCTAssertEqual("weekdays", weekly.pattern)
        XCTAssertEqual([3], weekly.weekdays)

        var noStart = lisinopril(frequency: "twice_daily", startedOn: nil)
        noStart.reminder_times = ["09:00", "21:00"]
        let twice = scheduleOf(noStart, "2026-09-26")
        XCTAssertEqual("daily", twice.pattern)
        XCTAssertEqual(["09:00", "21:00"], twice.slots.map { $0.time })
        XCTAssertEqual("2026-09-26", twice.anchor_date)

        let stored = sched("interval", [slot("08:00")], every: 3)
        XCTAssertEqual(stored, scheduleOf(lisinopril(schedule: stored), "2026-09-26"))

        // A stored schedule without an anchor is anchored on the start date, else today — the
        // server's with_anchor rule, so the phase never floats with the day being asked about.
        var unanchored = stored
        unanchored.anchor_date = nil
        XCTAssertEqual("2026-01-10", scheduleOf(lisinopril(schedule: unanchored), "2026-09-26").anchor_date)
        XCTAssertEqual(
            "2026-09-26",
            scheduleOf(lisinopril(startedOn: nil, schedule: unanchored), "2026-09-26").anchor_date
        )
        // The legacy derivation anchors on the date part only.
        XCTAssertEqual("2026-09-10", legacySchedule("weekly", "2026-09-10T08:00:00Z", []).anchor_date)
    }

    func testIsDueTodayIsDecidedByTheScheduleNeverTheServersDueToday() {
        // `due_today` was the server process's date (UTC), and an offline snapshot's
        // is the day it was cached — a zoneless schedule is read on the caller's own day.
        var daily = lisinopril(schedule: sched("daily", [slot("08:00")]))
        XCTAssertTrue(isDueToday(daily, "2026-09-08"))
        daily.due_today = false
        XCTAssertTrue(isDueToday(daily, "2026-09-08"))

        var monOnly = lisinopril(schedule: sched("weekdays", [slot("08:00")], weekdays: [0]))
        XCTAssertFalse(isDueToday(monOnly, "2026-09-08")) // a Tuesday
        XCTAssertTrue(isDueToday(monOnly, "2026-09-14")) // a Monday
        monOnly.due_today = true
        XCTAssertFalse(isDueToday(monOnly, "2026-09-08"))

        XCTAssertFalse(isDueToday(lisinopril(frequency: "as_needed"), "2026-09-08"))
    }

    func testIsDueTodayReadsAZonedScheduleOnItsOwnLocalDay() {
        // Pinned identically in web doseSchedule.test.ts and android TwinLogicTest.kt: the "Not
        // due today" chip must agree with the timed reminder, which fires on the schedule's
        // local day.
        var monday = sched("weekdays", [slot("08:00")], weekdays: [0])
        monday.tz = "Pacific/Auckland"
        var row = lisinopril(schedule: monday)
        // Sunday 20:00 UTC is already Monday 09:00 in Auckland: due, whatever the viewer's day
        // (Sunday on a UTC phone) or a stale `due_today: false` says.
        let sundayUtc = ISO8601DateFormatter().date(from: "2026-09-27T20:00:00Z")!
        row.due_today = false
        XCTAssertTrue(isDueToday(row, "2026-09-27", now: sundayUtc))
        // Monday 12:00 UTC is Tuesday 01:00 in Auckland: not due, though the viewer's day is Monday.
        let mondayUtc = ISO8601DateFormatter().date(from: "2026-09-28T12:00:00Z")!
        row.due_today = true
        XCTAssertFalse(isDueToday(row, "2026-09-28", now: mondayUtc))
    }

    func testTodayInIsTheCalendarDayInTheZone() {
        let at = ISO8601DateFormatter().date(from: "2026-09-27T20:00:00Z")!
        XCTAssertEqual("2026-09-28", todayIn("Pacific/Auckland", now: at))
        XCTAssertEqual("2026-09-27", todayIn("UTC", now: at))
        XCTAssertEqual(
            "2026-09-26",
            todayIn("America/Los_Angeles", now: ISO8601DateFormatter().date(from: "2026-09-27T04:05:00Z")!)
        )
        // A zone this device doesn't know reads as UTC, like the server's `local_today`.
        XCTAssertEqual("2026-09-27", todayIn("Not/AZone", now: at))
    }

    func testAnEditKeepsTheSchedulesOwnZoneAndTheEditorNamesIt() {
        // Saving an edit never re-stamps a stored zone with the editor's (the item
        // may be someone else's, in their zone); only a zoneless schedule takes the editor's.
        var sydney = sched("daily", [slot("18:00")], remind: true)
        sydney.tz = "Australia/Sydney"
        var zoneless = sydney
        zoneless.tz = nil
        XCTAssertEqual("Australia/Sydney", scheduleZone(sydney, own: "Europe/London"))
        XCTAssertEqual("Europe/London", scheduleZone(zoneless, own: "Europe/London"))
        XCTAssertEqual(
            "Australia/Sydney",
            normalizeForSave(sydney, scheduleZone(sydney, own: "Europe/London")).tz
        )
        // The helper line under "Remind me at these times" — web DoseScheduleEditor's words.
        XCTAssertEqual("Times are in Australia/Sydney", scheduleZoneLine(sydney, own: "Europe/London"))
        XCTAssertEqual("Uses your time zone: Australia/Sydney", scheduleZoneLine(sydney, own: "Australia/Sydney"))
        XCTAssertEqual("Uses your time zone: Europe/London", scheduleZoneLine(zoneless, own: "Europe/London"))
    }

    // --- widget Meds slices (port twin: android widget/WidgetRefresh.kt medsSlices) ----------

    func testWidgetPrivateRegimenNamesAreNeutral() {
        var medication = lisinopril(id: "m", name: "SECRET-HRT")
        medication.kind = "medication"
        medication.exclude_from_processing = true
        var supplement = lisinopril(id: "s", name: "SECRET-SUPPLEMENT")
        supplement.kind = "supplement"
        supplement.exclude_from_processing = true
        let publicItem = lisinopril(id: "p", name: "Vitamin D3")
        let rows = WidgetRefresh.medsSlices([medication, supplement, publicItem], today: "2026-09-08").meds
        XCTAssertEqual("Medication reminder", rows.first { $0.id == "m" }?.name)
        XCTAssertEqual("Supplement reminder", rows.first { $0.id == "s" }?.name)
        XCTAssertEqual("Vitamin D3", rows.first { $0.id == "p" }?.name)
    }

    /// A "Keep private" event (its own marker, or `effective_private` from a private linked
    /// record/document/supplement) shows one neutral title on the widgets and the watch.
    /// TWIN: android WidgetFreshnessTest.privateEventTitlesStayOffTheWidgetsAndTheWatch.
    func testWidgetPrivateEventTitlesAreNeutral() throws {
        func event(_ extra: String) throws -> EventOut {
            try JSONDecoder().decode(EventOut.self, from: Data(("""
            {"id":"e","member_id":"m","event_type":"appointment","title":"SECRET PrEP follow-up",
             "scheduled_for":"2026-09-07","status":"scheduled"\(extra)}
            """).utf8))
        }
        XCTAssertEqual("Reminder", WidgetRefresh.privateEventTitle)
        XCTAssertEqual("Reminder", WidgetRefresh.widgetEventTitle(try event(#","effective_private":true"#)))
        XCTAssertEqual("Reminder", WidgetRefresh.widgetEventTitle(try event(#","exclude_from_processing":true"#)))
        let older = try event("")
        XCTAssertFalse(older.effective_private, "absent on an older server reads as not private")
        XCTAssertEqual("SECRET PrEP follow-up", WidgetRefresh.widgetEventTitle(older))
    }

    func testWidgetCountsAndListsOnlyWhatIsDueToday() {
        let tuesday = "2026-09-08"
        var daily = lisinopril(id: "d", name: "Daily", schedule: sched("daily", [slot("08:00"), slot("20:00")]))
        daily.target_per_day = 2
        daily.doses_today = 1
        var monOnly = lisinopril(id: "m", name: "Monday", schedule: sched("weekdays", [slot("09:00")], weekdays: [0]))
        monOnly.target_per_day = 1
        let prn = lisinopril(id: "p", name: "Prn", frequency: "as_needed")

        let r = WidgetRefresh.medsSlices([daily, monOnly, prn], today: tuesday, context: resolveFormatContext(
            AccountFormatPreferences(country: "GB", timezone: "UTC"), DisplayRuntime(locale: "en-US", timezone: "UTC")))
        // The Monday-only item is neither owed nor listed on a Tuesday.
        XCTAssertEqual(1, r.doses?.taken)
        XCTAssertEqual(2, r.doses?.target)
        XCTAssertEqual(["d", "p"], r.meds.map { $0.id })
        // The row's time is the first timed dose slot; an as-needed item has none.
        XCTAssertEqual(["08:00", ""], r.meds.map { $0.time })
        // Carried so a widget tap is counted in as the rebuild counts it (`withDoseLogged`).
        XCTAssertEqual([1, 0], r.meds.map { $0.dosesToday })
        XCTAssertEqual([2, nil], r.meds.map { $0.perDay })

        // On a Monday it counts and lists — from the schedule, never a stale server `due_today`
        // (a snapshot's flag is the day it was cached).
        let monday = WidgetRefresh.medsSlices([daily, monOnly], today: "2026-09-14")
        XCTAssertEqual(1, monday.doses?.taken)
        XCTAssertEqual(3, monday.doses?.target)
        XCTAssertEqual(["d", "m"], monday.meds.map { $0.id })
        var stale = monOnly
        stale.due_today = false
        XCTAssertEqual(3, WidgetRefresh.medsSlices([daily, stale], today: "2026-09-14").doses?.target)
        XCTAssertNil(WidgetRefresh.medsSlices([prn], today: tuesday).doses)
    }

    // TWIN: Python tests/test_lab_units.py ↔ web/src/lib/labs.test.ts ↔ Android
    // TwinLogicTest.kt ↔ iOS TwinLogicTests.swift; execute the same frozen JSON rows.
    // LAB_UNIT_VECTORS_V1_BEGIN
    private let labUnitVectorsJson = #"""
{
  "normalise": [["umol/L","µmol/l"],["µmol/l","µmol/l"],["μmol/L","µmol/l"],[" UMOL / L ","µmol/l"],["\tμmol\u00a0/ L\n","µmol/l"],["ug/L","µg/l"],["uIU/mL","µiu/ml"],["uL","µl"],["U/L","u/l"],["IU/L","iu/l"],["ugly/L","ugly/l"],["mmol/mol","mmol/mol"],["mmol*mol","mmol*mol"],[null,""],["10^3/uL","10^3/µl"],["K/uL","k/µl"],["x10E3/uL","x10e3/µl"],["cells/uL","cells/µl"],["pg/uL","pg/µl"],["ug/uL","µg/µl"],["mU/L","mu/l"],["mg/U","mg/u"],["U/uL","u/µl"],["/ug","/µg"]],
  "factors": [["hba1c",62,"mmol/mol","%",7.8229801445694935],["total_cholesterol",38.67,"mg/dL","mmol/L",1],["ldl",38.67,"mg/dL","mmol/L",1],["hdl",38.67,"mg/dL","mmol/L",1],["triglycerides",88.57,"mg/dL","mmol/L",1],["glucose_fasting",18.016,"mg/dL","mmol/L",1],["glucose_random",18.016,"mg/dL","mmol/L",1],["creatinine",1,"mg/dL","µmol/L",88.4],["bilirubin",1,"mg/dL","µmol/L",17.1],["calcium",4,"mg/dL","mmol/L",1],["hemoglobin",13,"g/dL","g/L",130]]
}
"""#
    // LAB_UNIT_VECTORS_V1_END

    func testLabUnitGoldenVectors() throws {
        let vectors = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(labUnitVectorsJson.utf8)) as? [String: [[Any]]])
        for row in try XCTUnwrap(vectors["normalise"]) {
            XCTAssertEqual(row[1] as? String, normaliseLabUnit(row[0] as? String))
        }
        for row in try XCTUnwrap(vectors["factors"]) {
            let value = try XCTUnwrap(row[1] as? Double)
            let expected = try XCTUnwrap(row[4] as? Double)
            XCTAssertEqual(expected, convertLabValue(row[0] as! String, value, row[2] as? String, row[3] as? String) ?? .nan, accuracy: 1e-9)
        }
        for unit in ["umol/L", "µmol/l", "μmol/L", " UMOL / L ", "\tμmol\u{00a0}/ L\n"] {
            XCTAssertEqual(78, convertLabValue("creatinine", 78, unit, " µMOL / L ") ?? .nan, accuracy: 1e-9)
        }
        XCTAssertNil(convertLabValue("creatinine", 78, "U/L", "µmol/L"))
        XCTAssertNil(convertLabValue("custom", 1, "IU/L", "µIU/L"))
        XCTAssertNil(convertLabValue("custom", 1, "µg/L", "µg/mL"))
        XCTAssertEqual("ug/L", canonicalUnit("custom", ["ug/L", " μg / L "]))
        XCTAssertEqual("µg^2", normaliseLabUnit("ug^2"))
        XCTAssertEqual("µl·l", normaliseLabUnit("uL·L"))
        XCTAssertEqual("umolar/l", normaliseLabUnit("umolar/L"))
        XCTAssertEqual("1 result converted to % · 3 results in another unit are not shown.", unitNote(1, 3, "%"))
    }

    func testLabPrototypeKeysAreOpaqueAnalytesAndUnits() {
        for key in ["constructor", "__proto__", "toString", "hasOwnProperty"] {
            XCTAssertNil(canonicalUnit(key, [nil, nil]))
            XCTAssertEqual("ng/mL", canonicalUnit(key, ["ng/mL", "ng/mL"]))
            XCTAssertNil(canonicalUnit(key, ["ng/mL", "µg/L"]))
            XCTAssertNil(convertLabValue(key, 0.004, "mg/dL", "mmol/L"))
            XCTAssertEqual(0.004, convertLabValue(key, 0.004, "ng/mL", "ng/mL") ?? .nan, accuracy: 1e-12)
            XCTAssertEqual(key, canonicalUnit("custom", [key, key]))
            XCTAssertNil(convertLabValue("hba1c", 0.004, key, "%"))
            XCTAssertNil(convertLabValue("hba1c", 0.004, "%", key))
            XCTAssertEqual(0.004, convertLabValue("custom", 0.004, key, key) ?? .nan, accuracy: 1e-12)
        }
    }

    func testLabMicroAliasesAtEachUnitComponent() {
        for unit in ["10^3/uL", "K/uL", "x10E3/uL", "cells/uL", "pg/uL", "ug/uL"] {
            let target = unit.replacingOccurrences(of: "u", with: "µ")
            XCTAssertEqual(unit, canonicalUnit("platelets", [unit, target]))
            XCTAssertEqual(123, convertLabValue("platelets", 123, unit, target) ?? .nan, accuracy: 1e-9)
            XCTAssertEqual(123, convertLabValue("platelets", 123, target, unit) ?? .nan, accuracy: 1e-9)
        }
    }

    // TWIN: web/src/lib/labs.test.ts ↔ Android TwinLogicTest.kt ↔ iOS TwinLogicTests.swift.
    // LAB_TREND_VECTORS_V1_BEGIN
    private let labTrendVectorsJson = #"""
{
  "series": [
    ["custom",[[1,"mg/L"],[2,"ug/L"]],"ug/L",[2],0,1,"1 result in another unit is not shown."],
    ["custom",[[1," MG/L"],[2,"mg/l"]],"mg/l",[1,2],0,0,null],
    ["custom",[[1,null],[2,null]],null,[1,2],0,0,null],
    ["custom",[[1,"mg/L"],[2,null]],null,[2],0,1,"1 result in another unit is not shown."],
    ["custom",[[1,null],[2,"mg/L"]],"mg/L",[2],0,1,"1 result in another unit is not shown."],
    ["custom",[[1,"mg/L"],[2,"ug/L"],[3,"mg/L"]],"mg/L",[1,3],0,1,"1 result in another unit is not shown."],
    ["custom",[[1,"ug/L"],[2," μg / L "]]," μg / L ",[1,2],0,0,null],
    ["hba1c",[[62,"mmol/mol"],[7,"%"]],"%",[7.8229801445694935,7],1,0,"1 result converted to %."],
    ["custom",[[1,null],[2,""],[3,"  "]],null,[1,2,3],0,0,null],
    ["hba1c",[[1,null],[2,null]],"%",[],0,2,"2 results in another unit are not shown."],
    ["custom",[],null,[],0,0,null],
    ["custom",[[1,"mg/L","2026-10-16","f0000000-0000-4000-8000-000000000001"],[2,"ug/L","2026-10-16","90000000-0000-4000-8000-000000000002"]],"mg/L",[1],0,1,"1 result in another unit is not shown."]
  ]
}
"""#
    // LAB_TREND_VECTORS_V1_END

    func testLabTrendsUseOneUnitAndCountExclusions() throws {
        let vectors = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(labTrendVectorsJson.utf8)) as? [String: [[Any]]])
        for row in try XCTUnwrap(vectors["series"]) {
            let rows = try XCTUnwrap(row[1] as? [[Any]])
            let source = rows.enumerated().map { i, p in
                LabTrendPoint(panel_id: p.count > 3 ? p[3] as! String : "p\(i)",
                    collected_on: p.count > 2 ? p[2] as! String : "2026-10-\(10 + i)",
                    value: p[0] as? Double, unit: p[1] as? String, ref_low: nil, ref_high: nil, id: "r\(i)")
            }
            for input in [source, Array(source.reversed())] {
                let before = input
                let plot = labTrendSeries(row[0] as! String, input)
                XCTAssertEqual(row[2] as? String, plot.unit)
                XCTAssertEqual(row[3] as? [Double], plot.points.map { $0.value })
                XCTAssertEqual(row[4] as? Int, plot.converted)
                XCTAssertEqual(row[5] as? Int, plot.excluded)
                XCTAssertEqual(row[6] as? String, unitNote(plot.converted, plot.excluded, plot.unit))
                XCTAssertEqual(before, input)
            }
        }
        let samePanel = [2.0, 1.0].map { value in
            LabTrendPoint(panel_id: "f0000000-0000-4000-8000-000000000001",
                collected_on: "2026-10-16", value: value, unit: "mg/L", ref_low: nil, ref_high: nil, id: "r\(value)")
        }
        let before = samePanel
        XCTAssertEqual([2.0, 1.0], labTrendSeries("custom", samePanel).points.map { $0.value })
        XCTAssertEqual(before, samePanel)
    }

    // TWIN: Python tests/test_lab_units.py (payload drift only) ↔ web/src/lib/labs.test.ts
    // ↔ Android TwinLogicTest.kt ↔ iOS TwinLogicTests.swift.
    // LAB_DISPLAY_VECTORS_V1_BEGIN
    private let labDisplayVectorsJson = #"""
{
  "numeric": [
    ["hba1c",7.8229801445694935,"%","en-GB","7.8"],
    ["hba1c",7,"%","en-GB","7.0"],
    ["hba1c",62.5,"mmol/mol","en-GB","63"],
    ["hba1c",-62.5,"mmol/mol","en-GB","-63"],
    ["hba1c",7.85,"%","en-GB","7.9"],
    ["hba1c",-7.85,"%","en-GB","-7.9"],
    ["ldl",0.005,"mmol/L","en-GB","0.01"],
    ["ldl",-0.005,"mmol/L","en-GB","-0.01"],
    ["ldl",1.005,"mmol/L","en-GB","1.01"],
    ["ldl",-1.005,"mmol/L","en-GB","-1.01"],
    ["creatinine",0.845,"mg/dL","en-GB","0.85"],
    ["psa",0.004,"ng/mL","en-GB","0.004"],
    ["tsh",0.005,"mIU/L","en-GB","0.005"],
    ["troponin_i",0.012,"ng/mL","en-GB","0.012"],
    ["custom",0.30000000000000004,"mg/L","en-GB","0.3"],
    ["custom",1.005,"mg/L","en-GB","1.005"],
    ["custom",1.2,"mg/L","en-GB","1.2"],
    ["custom",-0.0,"mg/L","en-GB","0"],
    ["ldl",0,"mmol/L","en-GB","0"],
    ["ldl",-0.004,"mmol/L","en-GB","0"],
    ["hba1c",0,"%","en-GB","0.0"],
    ["custom",null,null,"en-GB","—"],
    ["hba1c",7.8229801445694935,"%","de-DE","7,8"],
    ["ldl",1234.567,"mmol/L","de-DE","1234,57"],
    ["ldl",1.005,"mmol/L","invalid_locale","1.01"],
    ["ldl",1.005,"mmol/L","de-a","1.01"],
    ["hba1c",7.85," % ","en-GB","7.9"],
    ["creatinine",0.845," μMOL / L ","en-GB","0.85"],
    ["hba1c",0.004,"ng/mL","en-GB","0.004"],
    ["ldl",1.005,"mg/L","en-GB","1.005"],
    ["custom",1e-10,"mg/L","en-GB","0.0000000001"],
    ["custom",1.23456789014,"mg/L","en-GB","1.2345678901"],
    ["custom",-1.23456789015,"mg/L","en-GB","-1.2345678902"],
    ["constructor",0.004,null,"en-GB","0.004"],
    ["constructor",0.004,"ng/mL","en-GB","0.004"],
    ["constructor",0.004,"constructor","en-GB","0.004"],
    ["hba1c",0.004,"constructor","en-GB","0.004"],
    ["ldl",0.004,"constructor","en-GB","0.004"],
    ["__proto__",0.004,null,"en-GB","0.004"],
    ["__proto__",0.004,"ng/mL","en-GB","0.004"],
    ["__proto__",0.004,"__proto__","en-GB","0.004"],
    ["hba1c",0.004,"__proto__","en-GB","0.004"],
    ["ldl",0.004,"__proto__","en-GB","0.004"],
    ["toString",0.004,null,"en-GB","0.004"],
    ["toString",0.004,"ng/mL","en-GB","0.004"],
    ["toString",0.004,"toString","en-GB","0.004"],
    ["hba1c",0.004,"toString","en-GB","0.004"],
    ["ldl",0.004,"toString","en-GB","0.004"],
    ["hasOwnProperty",0.004,null,"en-GB","0.004"],
    ["hasOwnProperty",0.004,"ng/mL","en-GB","0.004"],
    ["hasOwnProperty",0.004,"hasOwnProperty","en-GB","0.004"],
    ["hba1c",0.004,"hasOwnProperty","en-GB","0.004"],
    ["ldl",0.004,"hasOwnProperty","en-GB","0.004"]
  ]
}
"""#
    // LAB_DISPLAY_VECTORS_V1_END

    func testLabDisplayGoldenVectors() throws {
        let vectors = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(labDisplayVectorsJson.utf8)) as? [String: [[Any]]])
        for row in try XCTUnwrap(vectors["numeric"]) {
            XCTAssertEqual(row[4] as? String, formatLabValue(row[0] as! String, row[1] as? Double, row[2] as? String, locale: row[3] as! String))
        }
        let converted = try XCTUnwrap(convertLabValue("hba1c", 62, "mmol/mol", "%"))
        XCTAssertEqual("7.8", formatLabValue("hba1c", converted, "%", locale: "en-GB"))
        XCTAssertEqual(62 / 10.929 + 2.15, converted, accuracy: 1e-12)
        XCTAssertNotEqual(7.8, converted)
        XCTAssertEqual("0.3", formatLabValue("custom", 0.1 + 0.2, "mg/L", locale: "en-GB"))
        for value in [Double.nan, Double.infinity, -Double.infinity] {
            XCTAssertEqual("—", formatLabValue("hba1c", value, "%", locale: "en-GB"))
        }
    }

    // --- Labs: unit conversion ----------------------------------------------------------
    // TWIN: Python tests/test_lab_units.py ↔ web/src/lib/labs.test.ts ↔ Android
    // TwinLogicTest.kt ↔ iOS TwinLogicTests.swift.
    //
    // The factors are clinically critical: if a number here moves without web and Android
    // moving, one platform is charting a different patient.

    func testHba1cConvertsBetweenIfccAndDcctRatherThanPlottingBoth() {
        // 42 mmol/mol IS 6.0 % — plotted raw against 6.2 % on an axis labelled "%" it drew a
        // steep RISE, i.e. an improvement rendered as a sixfold deterioration.
        XCTAssertEqual(6.0, convertLabValue("hba1c", 42.0, "mmol/mol", "%") ?? .nan, accuracy: 0.05)
        XCTAssertEqual(6.2, convertLabValue("hba1c", 6.2, "%", "%") ?? .nan, accuracy: eps)
        XCTAssertEqual("%", canonicalUnit("hba1c", ["%", "mmol/mol"]))
    }

    func testLipidsAndGlucoseConvertFromMgPerDl() {
        XCTAssertEqual(2.586, convertLabValue("ldl", 100.0, "mg/dL", "mmol/L") ?? .nan, accuracy: 0.005)
        XCTAssertEqual(
            4.995, convertLabValue("glucose_fasting", 90.0, "mg/dL", "mmol/L") ?? .nan, accuracy: 0.005)
        XCTAssertEqual(
            1.694, convertLabValue("triglycerides", 150.0, "mg/dL", "mmol/L") ?? .nan, accuracy: 0.005)
        XCTAssertEqual(140.0, convertLabValue("hemoglobin", 14.0, "g/dL", "g/L") ?? .nan, accuracy: 0.05)
    }

    func testAnUnconvertibleUnitIsExcludedNeverCoerced() {
        // Silent coercion is exactly how the mixed-unit bug hid; returning nil makes the caller
        // drop the point and say so.
        XCTAssertNil(convertLabValue("hba1c", 5.0, "bananas", "%"))
        XCTAssertNil(convertLabValue("ldl", 3.0, nil, "mmol/L"))
    }

    func testCanonicalUnitFallsBackToTheUnitASeriesAlreadyAgreesOn() {
        XCTAssertEqual("ng/mL", canonicalUnit("custom_thing", ["ng/mL", "ng/mL"]))
        XCTAssertNil(canonicalUnit("custom_thing", ["ng/mL", "µg/L"]))
        XCTAssertNil(canonicalUnit("hep_c_ab", [nil, nil]))
    }

    func testTheChartSaysOutLoudWhatItConvertedAndWhatItDropped() {
        XCTAssertEqual("2 results converted to %.", unitNote(2, 0, "%"))
        XCTAssertEqual("1 result in another unit is not shown.", unitNote(0, 1, "%"))
        XCTAssertNil(unitNote(0, 0, "%"))
    }

    func testARawAnalyteSlugNeverReachesTheScreen() {
        XCTAssertEqual("Hep c ab", humanizeAnalyte("hep_c_ab"))
    }

    // --- Labs: qualitative flag (web twin: labs.ts; Android twin: TwinLogicTest.kt) ----------

    func testQualitativeResultIsNeverFlaggedNormalForLackOfANumber() {
        // A REACTIVE hepatitis serology has no numeric value at all; it used to be stamped
        // `normal` at write time and rendered a green "Normal" badge.
        XCTAssertEqual("abnormal", computeQualitativeFlag("REACTIVE", "Non-reactive"))
        XCTAssertEqual("normal", computeQualitativeFlag("Negative", "Negative"))
        XCTAssertEqual("normal", computeQualitativeFlag("Not detected", "Negative"))
        XCTAssertEqual("indeterminate", computeQualitativeFlag("0.3", "<0.5"))
        XCTAssertEqual("indeterminate", computeQualitativeFlag("Group A", "Group B"))
    }

    // Each range's source, the report's own flag, and no catalogue
    // critical thresholds. TWIN: shared vectors tests/fixtures/lab_reference_ranges_v1.json ↔ web
    // labs.test.ts ↔ Android TwinLogicTest ↔ tests/test_lab_reference_ranges.py.
    func testLabReferenceRangeSourcesFollowTheSharedVectors() throws {
        let url = try XCTUnwrap(Bundle(for: TwinLogicTests.self).url(forResource: "lab_reference_ranges_v1", withExtension: "json"))
        let fixture = try XCTUnwrap(try JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
        func str(_ o: [String: Any], _ key: String) -> String? { o[key] as? String }
        func num(_ o: [String: Any], _ key: String) -> Double? { (o[key] as? NSNumber)?.doubleValue }
        let copy = try XCTUnwrap(fixture["copy"] as? [String: String])
        XCTAssertEqual(copy["suggested_suffix"], SUGGESTED_SUFFIX)
        XCTAssertEqual(copy["report_flag_label"], REPORT_FLAG_LABEL)
        XCTAssertEqual(copy["report_flag_not_marked"], REPORT_FLAG_NOT_MARKED)
        XCTAssertEqual(copy["range_unread_note"], RANGE_UNREAD_NOTE)
        XCTAssertEqual(copy["lab_dialog_intro"], LAB_DIALOG_INTRO)
        XCTAssertEqual(copy["collection_date_needed"], COLLECTION_DATE_NEEDED)
        XCTAssertEqual(copy["lab_disclaimer"], LAB_DISCLAIMER)
        XCTAssertEqual(fixture["report_flag_options"] as? [String], REPORT_FLAG_OPTIONS)
        // The options read as the FLAG_LABEL twin, after a leading "Not marked".
        XCTAssertEqual(REPORT_FLAG_OPTIONS.map(flagLabel), ["Low", "High", "Critical low", "Critical high", "Abnormal"])

        let suffixes = try XCTUnwrap(fixture["ref_source_suffix"] as? [[String: Any]])
        XCTAssertEqual(suffixes.count, 4)
        for row in suffixes { XCTAssertEqual(refSourceSuffix(str(row, "ref_source")), str(row, "expected")) }

        let seeds = try XCTUnwrap(fixture["seed_ref_source"] as? [[String: Any]])
        XCTAssertEqual(seeds.count, 4)
        for row in seeds {
            XCTAssertEqual(seedRefSource(num(row, "printed_low"), num(row, "printed_high"),
                num(row, "filled_low"), num(row, "filled_high")), str(row, "expected"), str(row, "name") ?? "")
        }

        let flags = try XCTUnwrap(fixture["row_flag"] as? [[String: Any]])
        XCTAssertEqual(flags.count, 10)
        for row in flags {
            let name = str(row, "name") ?? ""
            XCTAssertEqual(rowFlag(str(row, "report_flag"), num(row, "value"), num(row, "ref_low"), num(row, "ref_high"),
                str(row, "value_text"), str(row, "ref_text")), str(row, "expected"), name)
            // Without a recorded flag the row flag IS the range comparison.
            if str(row, "report_flag") == nil {
                XCTAssertEqual(autoFlag(num(row, "value"), num(row, "ref_low"), num(row, "ref_high"),
                    valueText: str(row, "value_text"), refText: str(row, "ref_text")), str(row, "expected"), name)
            }
        }

        let ranges = try XCTUnwrap(fixture["seed_range"] as? [[String: Any]])
        XCTAssertEqual(ranges.count, 5)
        for row in ranges {
            let expected = try XCTUnwrap(row["expected"] as? [String: Any])
            XCTAssertEqual(seedRange(num(row, "printed_low"), num(row, "printed_high"), num(row, "catalog_low"), num(row, "catalog_high")),
                SeedRange(low: num(expected, "low"), high: num(expected, "high"), source: str(expected, "source")),
                str(row, "name") ?? "")
        }
    }

    // A suggestion holds only in a unit it can be stated in: the catalogue range re-stated in a row's
    // unit, converted only the way convertLabValue converts. TWIN: `suggested_range_in` of
    // tests/fixtures/lab_reference_ranges_v1.json ↔ web labs.test.ts ↔ Android TwinLogicTest.
    func testSuggestedRangeInFollowsTheSharedVectors() throws {
        let url = try XCTUnwrap(Bundle(for: TwinLogicTests.self).url(forResource: "lab_reference_ranges_v1", withExtension: "json"))
        let fixture = try XCTUnwrap(try JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
        func str(_ o: [String: Any], _ key: String) -> String? { o[key] as? String }
        func num(_ o: [String: Any], _ key: String) -> Double? { (o[key] as? NSNumber)?.doubleValue }
        func close(_ expected: Double?, _ actual: Double?, _ name: String) {
            guard let expected else { XCTAssertNil(actual, name); return }
            guard let actual else { XCTFail(name); return }
            XCTAssertEqual(actual, expected, accuracy: 1e-9, name)
        }
        let vectors = try XCTUnwrap(fixture["suggested_range_in"] as? [[String: Any]])
        XCTAssertEqual(vectors.count, 8)
        for row in vectors {
            let name = str(row, "name") ?? ""
            let actual = suggestedRangeIn(try XCTUnwrap(str(row, "analyte")), num(row, "catalog_low"), num(row, "catalog_high"),
                str(row, "catalog_unit"), str(row, "unit"))
            guard let expected = row["expected"] as? [String: Any] else { XCTAssertNil(actual, name); continue }
            guard let actual else { XCTFail(name); continue }
            close(num(expected, "low"), actual.low, "\(name) (low)")
            close(num(expected, "high"), actual.high, "\(name) (high)")
        }
    }

    // Each result on a lab trend is drawn with its OWN range — one band only
    // when every plotted result shares one. TWIN: `trend_ranges` + `copy` of
    // tests/fixtures/lab_reference_ranges_v1.json ↔ web labs.test.ts ↔ Android TwinLogicTest.
    func testLabTrendRangesFollowTheSharedVectors() throws {
        let url = try XCTUnwrap(Bundle(for: TwinLogicTests.self).url(forResource: "lab_reference_ranges_v1", withExtension: "json"))
        let fixture = try XCTUnwrap(try JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
        func num(_ o: [String: Any], _ key: String) -> Double? { (o[key] as? NSNumber)?.doubleValue }
        func bounds(_ o: Any?) -> LabRangeBounds? {
            guard let o = o as? [String: Any] else { return nil }
            return LabRangeBounds(low: num(o, "low"), high: num(o, "high"))
        }
        let copy = try XCTUnwrap(fixture["copy"] as? [String: String])
        XCTAssertEqual(copy["ranges_differ_note"], RANGES_DIFFER_NOTE)
        XCTAssertEqual(copy["per_point_ranges_spoken"], PER_POINT_RANGES_SPOKEN)
        XCTAssertEqual(copy["reference_band_label"], REFERENCE_BAND_LABEL)
        XCTAssertEqual(copy["suggested_band_label"], SUGGESTED_BAND_LABEL)
        XCTAssertEqual(copy["some_suggested_note"], SOME_SUGGESTED_NOTE)

        let vectors = try XCTUnwrap(fixture["trend_ranges"] as? [[String: Any]])
        XCTAssertEqual(vectors.count, 12)
        for row in vectors {
            let points = try XCTUnwrap(row["points"] as? [[String: Any]]).map { p in
                LabPointRange(low: num(p, "low"), high: num(p, "high"), suggested: (p["suggested"] as? Bool) ?? false)
            }
            let expected = try XCTUnwrap(row["expected"] as? [String: Any])
            let perPoint = (expected["per_point"] as? [Any]).map { list in list.map { bounds($0) } }
            XCTAssertEqual(
                labTrendRanges(points),
                LabTrendRanges(
                    band: bounds(expected["band"]), perPoint: perPoint,
                    differ: (expected["differ"] as? Bool) ?? false, suggested: (expected["suggested"] as? Bool) ?? false
                ),
                (row["name"] as? String) ?? ""
            )
        }
    }

    private func trendPoint(
        _ id: String, _ value: Double, _ unit: String?, _ low: Double?, _ high: Double?,
        source: String? = nil, date: String = "2026-01-01", panel: String? = nil
    ) -> LabTrendPoint {
        LabTrendPoint(panel_id: panel ?? "p-\(id)", collected_on: date, value: value, unit: unit,
            ref_low: low, ref_high: high, ref_source: source, id: id)
    }

    func testALabTrendConvertsEachResultsOwnRangeOntoTheAxis() throws {
        // An HbA1c series moving from % (DCCT) to mmol/mol (IFCC) plots on the % axis; the IFCC
        // report's own 20–38 mmol/mol range is converted with it, never left in mmol/mol.
        let plot = labTrendSeries("hba1c", [
            trendPoint("a", 6.2, "%", 4.0, 5.6, source: "report", date: "2026-01-01"),
            trendPoint("b", 42, "mmol/mol", 20, 38, source: "suggested", date: "2026-02-01"),
        ])
        XCTAssertEqual(plot.unit, "%")
        let ranges = labTrendPointRanges("hba1c", plot)
        XCTAssertEqual(ranges.count, 2)
        XCTAssertEqual(ranges[0], LabPointRange(low: 4.0, high: 5.6, suggested: false))
        XCTAssertEqual(try XCTUnwrap(ranges[1].low), 20 / 10.929 + 2.15, accuracy: 1e-12)
        XCTAssertEqual(try XCTUnwrap(ranges[1].high), 38 / 10.929 + 2.15, accuracy: 1e-12)
        XCTAssertTrue(ranges[1].suggested)
        // 3.98–5.63 % is not the % report's 4.0–5.6, so each result keeps its own.
        XCTAssertTrue(labTrendRanges(ranges).differ)
    }

    func testALabRangeThatCannotBeConvertedDrawsNothing() {
        // There is no % → mmol/mol conversion, so a % range on a mmol/mol axis draws nothing.
        let onIfcc = LabTrendSeries(unit: "mmol/mol", newest: nil,
            points: [(point: trendPoint("a", 6.2, "%", 4.0, 5.6, source: "report"), value: 42)], converted: 1, excluded: 0)
        XCTAssertEqual(labTrendPointRanges("hba1c", onIfcc), [LabPointRange(low: nil, high: nil, suggested: false)])
        // A unitless axis cannot vouch for a range carrying a unit.
        let unitless = LabTrendSeries(unit: nil, newest: nil,
            points: [(point: trendPoint("a", 1.5, "mg/L", 1, 2, source: "suggested"), value: 1.5)], converted: 0, excluded: 0)
        XCTAssertEqual(labTrendPointRanges("custom", unitless), [LabPointRange(low: nil, high: nil, suggested: true)])
    }

    func testOnlyOurOwnSuggestionIsCalledSuggested() {
        let plot = labTrendSeries("custom", [
            trendPoint("a", 1, "mg/L", 1, 2, source: "user"),
            trendPoint("b", 1, "mg/L", 1, 2),
            trendPoint("c", 1, "mg/L", 1, 2, source: nil),
            trendPoint("d", 1, "mg/L", nil, 2, source: "suggested"),
        ])
        XCTAssertEqual(labTrendPointRanges("custom", plot).map { $0.suggested }, [false, false, false, true])
    }

    func testEachTrendPointKeepsItsOwnRangeEvenInOnePanelOnOneDate() {
        // One panel holding the analyte twice on one date: the panel id cannot tell the two
        // results apart, so each range is keyed by the RESULT id the chart point carries.
        let plot = labTrendSeries("custom", [
            trendPoint("r1", 2, "mg/L", 1, 3, panel: "p1"),
            trendPoint("r2", 5, "mg/L", 4, 6, panel: "p1"),
        ])
        let chart = labTrendChart("custom", memberId: "m", plot)
        XCTAssertEqual(chart.points.map { $0.id }, ["r1", "r2"])
        XCTAssertEqual(chart.points.map { $0.value }, [2, 5])
        XCTAssertEqual(chart.pointRanges["r1"], LabPointRange(low: 1, high: 3, suggested: false))
        XCTAssertEqual(chart.pointRanges["r2"], LabPointRange(low: 4, high: 6, suggested: false))
        XCTAssertNil(chart.ranges.band)
        XCTAssertTrue(chart.ranges.differ)
        // One shared range is a band, and the chart gets no per-result ranges at all.
        let shared = labTrendChart("custom", memberId: "m", labTrendSeries("custom", [
            trendPoint("r1", 2, "mg/L", 1, 6, date: "2026-01-01"),
            trendPoint("r2", 5, "mg/L", 1, 6, date: "2026-02-01"),
        ]))
        XCTAssertEqual(shared.ranges.band, LabRangeBounds(low: 1, high: 6))
        XCTAssertTrue(shared.pointRanges.isEmpty)
    }

    // TWIN: Android a_lab_trend_point_is_its_own_collection_day_in_every_zone ↔ web LabResultsCard.test.tsx.
    func testALabTrendPointIsItsOwnCollectionDayInEveryZone() {
        let previous = DateFormatPrefs.timeZone
        defer { DateFormatPrefs.timeZone = previous }
        for (zone, noon) in [("America/New_York", "2026-09-19T16:00:00Z"), ("Pacific/Auckland", "2026-09-19T00:00:00Z")] {
            DateFormatPrefs.timeZone = zone
            let chart = labTrendChart("custom", memberId: "m", labTrendSeries("custom", [
                trendPoint("a", 2, "mg/L", nil, nil, date: "2026-09-19"),
            ]))
            let at = measuredMillis(chart.points[0].measured_at)
            XCTAssertEqual(at, isoMillis(noon))
            XCTAssertEqual(fmtDay(at), fmtDate("2026-09-19"))
            // A custom range of that one day holds the point, whatever the offset.
            let day = chartWindow(at, at, 1, TimeRangeSel(preset: "custom", start: "2026-09-19", end: "2026-09-19"),
                nil, nil, dayZone: TimeZone(identifier: zone)!)
            XCTAssertTrue(day.winMin <= at && at <= day.winMax)
            XCTAssertEqual(fmtDay(day.winMin), fmtDay(day.winMax))
        }
        // Fourteen days back across the autumn clock change is still inside 14D.
        DateFormatPrefs.timeZone = "America/New_York"
        let first = measuredMillis(civilNoonIso("2026-10-25"))
        let last = measuredMillis(civilNoonIso("2026-11-08"))
        let preset = chartWindow(first, last, 9, TimeRangeSel(preset: "14d"), nil, nil,
            dayZone: TimeZone(identifier: "America/New_York")!)
        XCTAssertEqual(preset.winMin, first)
        XCTAssertEqual(preset.winMax, last)
    }

    func testAValueFarOutsideItsOwnRangeIsHighNeverCriticalFromACatalogue() {
        // A potassium of 6.8 used to preview "Critical high" from our catalogue's panic threshold.
        // Only the report can say critical now; the range comparison says high.
        XCTAssertEqual("high", autoFlag(6.8, 3.5, 5.1))
        XCTAssertEqual("low", autoFlag(2.1, 3.5, 5.1))
        XCTAssertEqual("indeterminate", autoFlag(25, nil, nil))
        XCTAssertEqual("critical_high", rowFlag("critical_high", 6.8, 3.5, 5.1, nil, nil))
    }

    // TWIN: Android LabPanelDetailTest.aSuggestedRangeSaysSoAndNoOtherSourceDoes.
    func testTheReportLineLabelsOnlyASuggestedRange() {
        let k = ReportLabResultItem(analyte: "potassium", value: 4.2, unit: "mmol/L", ref_low: 3.5, ref_high: 5.1, ref_source: "suggested")
        XCTAssertEqual(reportLabRange(k, locale: "en-GB"), " (3.5–5.1) (suggested)")
        var report = k; report.ref_source = "report"
        XCTAssertEqual(reportLabRange(report, locale: "en-GB"), " (3.5–5.1)")
        var high = k; high.ref_low = nil; high.ref_source = nil
        XCTAssertEqual(reportLabRange(high, locale: "en-GB"), " (–5.1)")
        var none = k; none.ref_low = nil; none.ref_high = nil
        XCTAssertEqual(reportLabRange(none, locale: "en-GB"), "")
    }

    // TWIN: web/src/lib/emailVerification.test.ts ↔ android TwinLogicTest.kt.
    // ASCII-only normalization and every copy/error vector must agree on all three clients.
    func testEmailVerificationNormalisesPastedCodes() {
        XCTAssertEqual("012345", normalizeCode(" 012 345 "))
        XCTAssertEqual("012345", normalizeCode("012-345"))
        XCTAssertEqual("012345", normalizeCode("\t012345\n"))
        XCTAssertEqual("012345", normalizeCode("012\u{0085}345"))
        XCTAssertEqual("012345", normalizeCode("\u{feff}012345"))
        XCTAssertEqual("012345", normalizeCode("012\u{00a0}345"))
        XCTAssertEqual("", normalizeCode("０１２３４５"))
    }

    func testEmailVerificationAcceptsExactlySixAsciiDigits() {
        XCTAssertEqual(6, CODE_LENGTH)
        XCTAssertTrue(isCompleteCode("012345"))
        XCTAssertTrue(isCompleteCode("012 345"))
        XCTAssertTrue(isCompleteCode("012\u{0085}345"))
        XCTAssertFalse(isCompleteCode("01234"))
        XCTAssertFalse(isCompleteCode("0123456"))
        XCTAssertFalse(isCompleteCode("01234a"))
        XCTAssertFalse(isCompleteCode("０１２３４５"))
    }

    func testEmailVerificationMapsStatusToBadgeAndAction() {
        XCTAssertEqual("Verified", emailBadge("verified"))
        XCTAssertEqual("Unverified", emailBadge("unverified"))
        XCTAssertNil(emailBadge("unchecked"))
        XCTAssertTrue(canVerify("unverified"))
        XCTAssertFalse(canVerify("verified"))
        XCTAssertFalse(canVerify("unchecked"))
    }

    func testEmailVerificationPinsTheSharedCopy() {
        XCTAssertEqual("That code is wrong or has expired.", CODE_INVALID_COPY)
        XCTAssertEqual("We sent a 6-digit code to a@b.c.", codeSentCopy("a@b.c"))
        XCTAssertEqual("If this address can be used, we sent a 6-digit code to a@b.c.", changeCodeSentCopy("a@b.c"))
        XCTAssertEqual("Didn't get it? Resend", RESEND_COPY)
        XCTAssertEqual("Verified", VERIFIED_COPY)
        XCTAssertEqual("Unverified", UNVERIFIED_COPY)
        XCTAssertEqual("Waiting for confirmation", PENDING_COPY)
    }

    func testEmailVerificationRecognisesTheVerificationSentBody() {
        XCTAssertTrue(isVerificationSent(["status": "verification_sent"]))
        XCTAssertFalse(isVerificationSent(["access_token": "x"]))
        XCTAssertFalse(isVerificationSent(nil))
    }

    private func emailCodeError(status: Int = 400, detail: Any? = nil) throws -> ApiError {
        let data = try JSONSerialization.data(withJSONObject: ["detail": detail ?? NSNull()])
        return .http(status: status, body: String(decoding: data, as: UTF8.self), contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
    }

    func testEmailCodeErrorUsesInvalidCodeCopyEvenWithAServerMessage() throws {
        let error = try emailCodeError(detail: ["code": "code_invalid", "message": "server detail"])
        XCTAssertEqual("That code is wrong or has expired.", codeErrorMessage(error))
        XCTAssertFalse(OfflinePolicy.isSessionRejected(error))
        XCTAssertFalse(OfflinePolicy.isApiRejection(error))
        XCTAssertFalse(outcomeUnknown(error))
    }

    func testEmailCodeErrorPreservesTerminalServerMessages() throws {
        let vectors = [
            ("signup_unavailable", "This sign-up can no longer be completed. Sign in, or reset your password."),
            ("email_unavailable", "That address can no longer be used. Try a different one."),
            ("other_failure", "This request can no longer be completed."),
        ]
        for (code, message) in vectors {
            XCTAssertEqual(message, codeErrorMessage(try emailCodeError(detail: ["code": code, "message": message])))
        }
    }

    func testEmailCodeErrorUsesInvalidCodeCopyWithoutAStructuredCode() throws {
        let details: [Any?] = [nil, "legacy detail", ["message": "legacy message"]]
        for detail in details {
            XCTAssertEqual("That code is wrong or has expired.", codeErrorMessage(try emailCodeError(detail: detail)))
        }
    }

    func testEmailCodeErrorLeavesOtherErrorsToTheCallersGenericCopy() throws {
        let errors: [Error] = [
            try emailCodeError(detail: ["code": "signup_unavailable"]),
            try emailCodeError(detail: ["code": "signup_unavailable", "message": 123] as [String: Any]),
            try emailCodeError(status: 500, detail: ["code": "signup_unavailable", "message": "server detail"]),
            NSError(domain: "offline", code: 0),
        ]
        for error in errors { XCTAssertNil(codeErrorMessage(error)) }
    }

    func testEmailStatusDecodesOlderSessionsAndPendingChanges() throws {
        let decoder = JSONDecoder()
        let old = try decoder.decode(Me.self, from: Data(#"{"id":"u","email":"a@b.c","display_name":"A"}"#.utf8))
        XCTAssertEqual("unchecked", old.email_status)
        XCTAssertNil(old.pending_email)
        let null = try decoder.decode(Me.self, from: Data(
            #"{"id":"u","email":"a@b.c","display_name":"A","email_status":null,"pending_email":null}"#.utf8
        ))
        XCTAssertEqual("unchecked", null.email_status)
        XCTAssertNil(null.pending_email)
        let pending = try decoder.decode(Me.self, from: Data(
            #"{"id":"u","email":"a@b.c","display_name":"A","email_status":"unverified","pending_email":"new@b.c"}"#.utf8
        ))
        XCTAssertEqual("unverified", pending.email_status)
        XCTAssertEqual("new@b.c", pending.pending_email)
    }

    // --- email in: parseEmail (web twin: parseEmail in lib/documents.ts; Android: ui/EmailPreview.kt)
    // Canonical vectors E1–E9, byte-identical in web documents.test.ts and Android
    // TwinLogicTest.kt. `preview` is emailPreviewText(parseEmail(raw)).

    private struct EmailVector {
        let id: String
        let raw: String
        let headers: [String: String]
        let body: String
        let preview: String
    }

    private let emailVectors: [EmailVector] = [
        EmailVector(
            id: "E1",
            raw: "From: Clinic <clinic@example.com>\nTo: me@example.com\nSubject: Your results\nDate: Tue, 14 Oct 2026 10:40:00 +0100\n\nHello,\nYour results are ready.",
            headers: [
                "from": "Clinic <clinic@example.com>",
                "to": "me@example.com",
                "subject": "Your results",
                "date": "Tue, 14 Oct 2026 10:40:00 +0100",
            ],
            body: "Hello,\nYour results are ready.",
            preview: "From: Clinic <clinic@example.com>\nTo: me@example.com\nDate: Tue, 14 Oct 2026 10:40:00 +0100\nSubject: Your results\n\nHello,\nYour results are ready."
        ),
        EmailVector(
            id: "E2",
            raw: "From: Clinic <clinic@example.com>\r\nTo: maya@example.com\r\nSubject: Your results\r\nDate: Tue, 14 Oct 2026 09:30:00 +0100\r\n\r\nHello Maya,\r\nYour results are ready.\r\n",
            headers: [
                "from": "Clinic <clinic@example.com>",
                "to": "maya@example.com",
                "subject": "Your results",
                "date": "Tue, 14 Oct 2026 09:30:00 +0100",
            ],
            body: "Hello Maya,\r\nYour results are ready.",
            preview: "From: Clinic <clinic@example.com>\nTo: maya@example.com\nDate: Tue, 14 Oct 2026 09:30:00 +0100\nSubject: Your results\n\nHello Maya,\r\nYour results are ready."
        ),
        EmailVector(
            id: "E3",
            raw: "Subject: A very\r\n long subject\r\nFrom: a@example.com\r\n\r\nBody line\r\n",
            headers: ["subject": "A very long subject", "from": "a@example.com"],
            body: "Body line",
            preview: "From: a@example.com\nSubject: A very long subject\n\nBody line"
        ),
        EmailVector(
            id: "E4",
            raw: "Content-Type: multipart/alternative; boundary=\"XYZ\"\n\n--XYZ\nContent-Type: text/html\n\n<p>Hi <b>there</b></p>\n--XYZ\nContent-Type: text/plain\n\nHi there\n--XYZ--\n",
            headers: ["content-type": "multipart/alternative; boundary=\"XYZ\""],
            body: "Hi there",
            preview: "Hi there"
        ),
        EmailVector(
            id: "E5",
            raw: "Content-Type: text/html\n\n<html><style>p{color:red}</style><p>Dear&nbsp;Maya,</p><p>See you on 14 Oct.</p></html>",
            headers: ["content-type": "text/html"],
            body: "Dear Maya,  See you on 14 Oct.",
            preview: "Dear Maya,  See you on 14 Oct."
        ),
        EmailVector(
            id: "E6",
            raw: "Content-Type: multipart/alternative; boundary=b1\nSubject: Html\n\n--b1\nContent-Type: text/html\n\n<style>p{color:red}</style><p>Hello <b>there</b></p>&nbsp;\n--b1--\n",
            headers: ["content-type": "multipart/alternative; boundary=b1", "subject": "Html"],
            body: "Hello  there",
            preview: "Subject: Html\n\nHello  there"
        ),
        EmailVector(
            id: "E7",
            raw: "Subject: No body",
            headers: ["subject": "No body"],
            body: "",
            preview: "Subject: No body"
        ),
        EmailVector(
            id: "E8",
            raw: "Subject: QP\n\nLine one is =\nlong\n\n\n\nEnd",
            headers: ["subject": "QP"],
            body: "Line one is long\n\nEnd",
            preview: "Subject: QP\n\nLine one is long\n\nEnd"
        ),
        EmailVector(
            id: "E9",
            raw: "X-Test: 1\nx-test: 2\n\nb",
            headers: ["x-test": "2"],
            body: "b",
            preview: "b"
        ),
        EmailVector(id: "E10", raw: "Content-Type: text/html\n\n" + String(repeating: "<style>", count: 16384) + "Clinical marker", headers: ["content-type": "text/html"], body: "Clinical marker", preview: "Clinical marker"),
        EmailVector(id: "E11", raw: "Subject:\u{00a0}Results\n\nBody", headers: ["subject": "Results"], body: "Body", preview: "Subject: Results\n\nBody"),
        EmailVector(id: "E12", raw: "Subject: BOM\n\n\u{feff}Body\u{feff}", headers: ["subject": "BOM"], body: "Body", preview: "Subject: BOM\n\nBody"),
        EmailVector(id: "E13", raw: "Subject:" + String(repeating: "\u{00a0}", count: 16384) + "X\u{2028}Y\n\nBody", headers: [:], body: "Body", preview: "Body"),
    ]

    func testParseEmailMatchesTheCanonicalVectors() {
        for v in emailVectors {
            let e = parseEmail(v.raw)
            XCTAssertEqual(e.headers, v.headers, v.id)
            XCTAssertEqual(e.body, v.body, v.id)
            XCTAssertEqual(emailPreviewText(e), v.preview, v.id)
        }
    }

    func testEmailParsingChecksCancellationDuringCpuWork() {
        var checks = 0
        XCTAssertThrowsError(try parseEmailChecked("Subject: Tags\n\n" + String(repeating: "<style>", count: 32768), checkCancellation: {
            checks += 1
            if checks == 5 { throw CancellationError() }
        })) { error in XCTAssertTrue(error is CancellationError) }
        XCTAssertEqual(checks, 5)
    }

    func testEmailParsingChecksCancellationInsideASingleLongHeader() {
        var checks = 0
        XCTAssertThrowsError(try parseEmailChecked("Subject:" + String(repeating: "\u{00a0}", count: 65536) + "X\u{2028}Y\n\nBody", checkCancellation: {
            checks += 1
            if checks == 5 { throw CancellationError() }
        })) { error in XCTAssertTrue(error is CancellationError) }
        XCTAssertEqual(checks, 5)
    }

    /// The same vectors as web documents.test.ts ↔ android TwinLogicTest.kt: the body is cut
    /// at 100,000 UTF-16 units (never mid surrogate pair) and the preview says so.
    func testEmailPreviewBodyIsCappedWithANote() {
        XCTAssertEqual(EMAIL_PREVIEW_MAX_CHARS, 100_000)
        XCTAssertEqual(PREVIEW_SHORTENED_NOTE, "Preview shortened. Download the original to read all of it.")
        let exact = parseEmail("Subject: Long\n\n" + String(repeating: "a", count: 100_000))
        XCTAssertFalse(exact.truncated)
        XCTAssertEqual(exact.body.utf16.count, 100_000)
        let long = parseEmail("Subject: Long\n\n" + String(repeating: "a", count: 100_000) + "TAIL")
        XCTAssertTrue(long.truncated)
        XCTAssertEqual(long.body, String(repeating: "a", count: 100_000))
        XCTAssertEqual(emailPreviewText(long), "Subject: Long\n\n" + String(repeating: "a", count: 100_000)
            + "\n\nPreview shortened. Download the original to read all of it.")
        let pair = parseEmail("Subject: Pair\n\n" + String(repeating: "a", count: 99_999) + "\u{1F600}b")
        XCTAssertTrue(pair.truncated)
        XCTAssertEqual(pair.body, String(repeating: "a", count: 99_999))
        // The plain-text document preview shares the cap and the note.
        XCTAssertEqual(cappedPreviewTextWithNote("short"), "short")
        XCTAssertEqual(cappedPreviewTextWithNote(String(repeating: "b", count: 100_001)),
                       String(repeating: "b", count: 100_000) + "\n\n" + PREVIEW_SHORTENED_NOTE)
        // The twin of web `cappedPreviewText`: the cut text and whether it was cut.
        XCTAssertEqual(cappedPreviewText("short").text, "short")
        XCTAssertFalse(cappedPreviewText("short").truncated)
        let cut = cappedPreviewText(String(repeating: "a", count: 99_999) + "\u{1F600}b")
        XCTAssertEqual(cut.text, String(repeating: "a", count: 99_999))
        XCTAssertTrue(cut.truncated)
    }

    func testIsEmailRecognisesRfc822AndEml() {
        func doc(_ name: String, _ type: String) -> DocumentOut {
            DocumentOut(id: "d1", member_id: "m1", filename: name, content_type: type, document_type: "email")
        }
        XCTAssertTrue(doc("email-2026-09-30.eml", "message/rfc822").isEmail())
        XCTAssertTrue(doc("Letter.EML", "application/octet-stream").isEmail())
        XCTAssertFalse(doc("results.pdf", "application/pdf").isEmail())
    }

    // --- email in: Inbox copy + logic (web twin: lib/inbox.ts; Android: ui/Inbox.kt) -----------
    // Canonical definitions and vectors, identical in web inbox.test.ts and Android TwinLogicTest.kt.

    func testDeletesInDaysRoundsUpAndNeverGoesNegative() {
        let day: Int64 = 86_400_000
        let now: Int64 = 1_790_000_000_000
        XCTAssertEqual(deletesInDays(now - 5_000, now), 0)
        XCTAssertEqual(deletesInDays(now - 1, now), 0)
        XCTAssertEqual(deletesInDays(now, now), 0)
        XCTAssertEqual(deletesInDays(now + 1, now), 1)
        XCTAssertEqual(deletesInDays(now + day, now), 1)
        XCTAssertEqual(deletesInDays(now + day + 1, now), 2)
        XCTAssertEqual(deletesInDays(now + 30 * day, now), 30)
        XCTAssertEqual(deletesInLabel(-3), "Deletes today")
        XCTAssertEqual(deletesInLabel(0), "Deletes today")
        XCTAssertEqual(deletesInLabel(1), "Deletes tomorrow")
        XCTAssertEqual(deletesInLabel(2), "Deletes in 2 days")
        XCTAssertEqual(deletesInLabel(30), "Deletes in 30 days")
    }

    func testInboxSectionsOrderAndHeadings() {
        XCTAssertEqual(SECTION_ORDER, ["ready", "held", "failed", "paused", "processing"])
        XCTAssertEqual(inboxSection("policy_paused"), "paused")
        XCTAssertEqual(sectionLabel("paused"), "Processing paused")
        let sections: [(String, String)] = [
            ("ready", "ready"), ("held", "held"), ("failed", "failed"), ("received", "processing"),
            ("processing", "processing"), ("filed", "processing"), ("weird", "processing"),
        ]
        for (status, section) in sections { XCTAssertEqual(inboxSection(status), section, status) }
        XCTAssertEqual(sectionLabel("ready"), "Ready to file")
        XCTAssertEqual(sectionLabel("held"), "From an unknown sender")
        XCTAssertEqual(sectionLabel("failed"), "Couldn't read")
        XCTAssertEqual(sectionLabel("processing"), "Reading…")
        XCTAssertEqual(sectionLabel("weird"), "weird")
    }

    func testInboxPreviewScanRefusalsUseTheExistingMapper() {
        for (status, detail) in [(422, "malware_detected: FixtureSignature"), (503, "malware_scanner_unavailable")] {
            let error = ApiError.http(status: status, body: "{\"detail\":\"\(detail)\"}", contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
            XCTAssertEqual(inboxPreviewFailureMessage(error), friendlyWriteError(error, "Fixture fallback"))
        }
    }

    func testInboxPreviewOtherFailuresKeepGenericCopy() {
        let failures: [Error] = [
            URLError(.notConnectedToInternet),
            ApiError.http(status: 503, body: "{\"detail\":\"Fixture outage\"}", contentType: "application/json", requestId: nil, retryAfterSeconds: nil),
            ApiError.http(status: 503, body: "malware_scanner_unavailable", contentType: "text/html", requestId: nil, retryAfterSeconds: nil),
            ApiError.http(status: 503, body: "malware_scanner_unavailable", contentType: nil, requestId: nil, retryAfterSeconds: nil),
            ApiError.http(status: 200, body: "{\"detail\":\"malware_scanner_unavailable\"}", contentType: "application/json", requestId: nil, retryAfterSeconds: nil),
            ApiError.http(status: 503, body: "{\"detail\":\"Other failure\",\"debug\":\"malware_detected\"}", contentType: "application/json", requestId: nil, retryAfterSeconds: nil),
            ApiError.http(status: 503, body: "{\"detail\":\"malware_scanner_unavailable\"", contentType: "application/json", requestId: nil, retryAfterSeconds: nil),
            ApiError.http(status: 503, body: "malware_scanner_unavailable", contentType: "application/json", requestId: nil, retryAfterSeconds: nil),
            ApiError.http(status: 503, body: "{\"detail\":\"malware_scanner_unavailable_extra\"}", contentType: "application/json", requestId: nil, retryAfterSeconds: nil),
            ApiError.http(status: 422, body: "{\"detail\":\"Other malware_detected error\"}", contentType: "application/json", requestId: nil, retryAfterSeconds: nil),
        ]
        for error in failures {
            XCTAssertEqual(inboxPreviewFailureMessage(error), "Couldn't load a preview — retry or open the file below.")
        }
    }

    func testInboxFilingScanRefusalsAreKnownOutcomes() {
        for (status, detail) in [(503, "malware_scanner_unavailable"), (422, "malware_detected: FixtureSignature")] {
            let error = ApiError.http(status: status, body: "{\"detail\":\"\(detail)\"}", contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
            XCTAssertEqual(inboxWriteFailureMessage(error), friendlyWriteError(error, "Fixture fallback"))
            XCTAssertNotEqual(inboxWriteFailureMessage(error), UNCONFIRMED_WRITE_MESSAGE)
        }
    }

    func testInboxScanCopyUsesOnlyTheValidatedDetail() {
        let cases = [
            (503, "malware_scanner_unavailable", "malware_detected", "Couldn't scan the file for malware — please try again shortly."),
            (422, "malware_detected: FixtureSignature", "malware_scanner_unavailable", "This file failed a malware scan and was not saved.")
        ]
        for (status, detail, debug, expected) in cases {
            let error = ApiError.http(status: status, body: "{\"detail\":\"\(detail)\",\"debug\":\"\(debug)\"}", contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
            XCTAssertEqual(inboxWriteFailureMessage(error), expected)
            XCTAssertEqual(inboxPreviewFailureMessage(error), expected)
        }
    }

    func testInboxFilingOtherLostAnswersRemainUnconfirmed() {
        let failures: [Error] = [
            URLError(.networkConnectionLost),
            ApiError.http(status: 503, body: "{\"detail\":\"Other failure\"}", contentType: "application/json", requestId: nil, retryAfterSeconds: nil),
            ApiError.http(status: 503, body: "{\"detail\":\"Other failure\",\"debug\":\"malware_scanner_unavailable\"}", contentType: "application/json", requestId: nil, retryAfterSeconds: nil),
            ApiError.http(status: 503, body: "{\"detail\":\"malware_scanner_unavailable\"", contentType: "application/json", requestId: nil, retryAfterSeconds: nil),
            ApiError.http(status: 503, body: "malware_scanner_unavailable", contentType: "text/html", requestId: nil, retryAfterSeconds: nil),
            ApiError.http(status: 503, body: "{\"detail\":\"malware_scanner_unavailable_extra\"}", contentType: "application/json", requestId: nil, retryAfterSeconds: nil),
            ApiError.http(status: 502, body: "{\"detail\":\"malware_scanner_unavailable\"}", contentType: "application/json", requestId: nil, retryAfterSeconds: nil),
            ApiError.http(status: 503, body: "{\"detail\":\"malware_detected: FixtureSignature\"}", contentType: "application/json", requestId: nil, retryAfterSeconds: nil),
        ]
        for error in failures { XCTAssertEqual(inboxWriteFailureMessage(error), UNCONFIRMED_WRITE_MESSAGE) }
    }

    func testInboundAddressScanningFieldIsOptionalForOlderServers() throws {
        let cases: [(String, Bool?)] = [
            ("{\"enabled\":false,\"attachments_scanned\":false}", false),
            ("{\"enabled\":true,\"attachments_scanned\":true}", true),
            ("{\"enabled\":false}", nil),
        ]
        for (json, expected) in cases {
            let address = try JSONDecoder().decode(InboundAddressOut.self, from: Data(json.utf8))
            XCTAssertEqual(address.attachments_scanned, expected)
        }
    }

    func testInboxPrivateProposalsNoteAndTitleFallback() {
        // Web inbox.test.ts ↔ Android TwinLogicTest.kt.
        XCTAssertEqual(PRIVATE_PROPOSALS_NOTE, "A private item doesn't add appointments to the calendar. Add one yourself if you need it.")
        let vectors: [(String?, String?, String)] = [
            (nil, "Fixture clinician", "Fixture clinician"),
            ("", "Fixture clinician", ""),
            ("Fixture title", "Fixture clinician", "Fixture title"),
            (nil, nil, ""),
        ]
        for (title, clinician, expected) in vectors {
            let p = InboxProposalOut(proposal_id: "p1", kind: "new", date: "2026-10-14", title: title, clinician: clinician)
            XCTAssertEqual(draftFor(p, memberId: "m1", edit: nil).title, expected)
        }
    }

    func testInboxLabelsMatchTheCanonicalTable() {
        XCTAssertNil(labHintLabel(-2))
        XCTAssertNil(labHintLabel(0))
        XCTAssertEqual(labHintLabel(1), "About 1 lab value found")
        XCTAssertEqual(labHintLabel(6), "About 6 lab values found")
        XCTAssertEqual(dropReasonLabel("logo"), "Logo or signature image")
        XCTAssertEqual(dropReasonLabel("tracking_pixel"), "Tracking image")
        XCTAssertEqual(dropReasonLabel("signature"), "Email signature file")
        XCTAssertEqual(dropReasonLabel("vcard"), "Contact card")
        XCTAssertEqual(dropReasonLabel("too_many_parts"), "Too many attachments")
        XCTAssertEqual(dropReasonLabel("infected"), "Blocked by the virus check")
        XCTAssertEqual(dropReasonLabel("blocked_type"), "Blocked: this file type can run code")
        XCTAssertEqual(dropReasonLabel("blocked_container"), "Blocked: it may contain files that run code")
        XCTAssertEqual(dropReasonLabel("unscanned"), "Couldn't be checked for viruses")
        XCTAssertEqual(attachmentsUnscannedNote, "This server doesn't check attachments for viruses. Only open files you were expecting.")
        XCTAssertEqual(dropReasonLabel(nil), "Left out")
        XCTAssertEqual(dropReasonLabel("weird"), "weird")
        XCTAssertEqual(dropReasonLabel("constructor"), "constructor")
        XCTAssertEqual(proposalKindLabel("new"), "New appointment")
        XCTAssertEqual(proposalKindLabel("reschedule"), "Changed appointment")
        XCTAssertEqual(proposalKindLabel("cancel"), "Cancelled appointment")
        XCTAssertEqual(proposalKindLabel("weird"), "weird")
        XCTAssertNil(homeInboxLine(0))
        XCTAssertEqual(homeInboxLine(1), "1 forwarded email to file")
        XCTAssertEqual(homeInboxLine(3), "3 forwarded emails to file")
        XCTAssertEqual(waitingLabel(1), "1 waiting")
        XCTAssertEqual(waitingLabel(4), "4 waiting")
        XCTAssertEqual(inboxItemTitle(subject: "Your results", from: "clinic@example.com"), "Your results")
        XCTAssertEqual(inboxItemTitle(subject: "", from: "clinic@example.com"), "clinic@example.com")
        XCTAssertEqual(inboxItemTitle(subject: "  ", from: nil), "Forwarded email")
        XCTAssertEqual(inboxItemTitle(subject: nil, from: nil), "Forwarded email")
        XCTAssertEqual(inboxNotificationTitle("inbox"), "A forwarded email is ready to file")
        XCTAssertEqual(inboxNotificationTitle("inbox_held"), "An email from an unknown sender is waiting")
        XCTAssertNil(inboxNotificationTitle("support"))
        XCTAssertEqual(trustedSenderChip(origin: "accepted", confirmed: true), "Added from Inbox")
        XCTAssertEqual(trustedSenderChip(origin: "accepted", confirmed: false), "Added from Inbox")
        XCTAssertEqual(trustedSenderChip(origin: "own", confirmed: true), "Confirmed")
        XCTAssertEqual(trustedSenderChip(origin: "own", confirmed: false), "Pending")
    }

    func testTrustNoteMatchesTheCanonicalTable() {
        let unknown = "From an unknown sender. We haven't opened it."
        let thisSender = "We couldn't confirm this came from this sender. Only accept it if you expected it."
        XCTAssertEqual(trustNote("unknown", "x@example.com"), unknown)
        XCTAssertEqual(trustNote("unknown", nil), unknown)
        XCTAssertEqual(
            trustNote("unverified", "maya@example.com"),
            "We couldn't confirm this came from maya@example.com. Only accept it if you expected it."
        )
        XCTAssertEqual(trustNote("unverified", nil), thisSender)
        XCTAssertEqual(trustNote("unverified", ""), thisSender)
        XCTAssertNil(trustNote("trusted", "a@example.com"))
        XCTAssertNil(trustNote(nil, nil))
    }

    func testProposalZoneNoteMatchesR48() {
        // web lib/inbox.ts ↔ Android ui/Inbox.kt ↔ iOS UI/Inbox.swift.
        let zones: [(String?, String?, String?)] = [
            ("America/New_York", "Europe/London", "New York time"),
            ("Europe/London", "Europe/London", nil),
            (nil, "Europe/London", nil),
            ("America/Argentina/Buenos_Aires", "Europe/Berlin", "Buenos Aires time"),
            ("Europe/London", nil, nil),
        ]
        for (tz, accountTz, note) in zones { XCTAssertEqual(proposalZoneNote(tz, accountTz), note) }
    }

    func testProposalZoneNoteSuppressesBlankZones() {
        for blank in ["", " \t\r\n"] {
            XCTAssertNil(proposalZoneNote(blank, "Europe/London"))
            XCTAssertNil(proposalZoneNote("Europe/London", blank))
        }
    }

    func testInboxDiscardIncludesReceivedAndProcessingAndRequiresWriteAccess() {
        for status in ["received", "processing", "policy_paused", "ready", "held", "failed"] {
            XCTAssertTrue(canDiscardInboxItem(status, editable: true), status)
            XCTAssertFalse(canDiscardInboxItem(status, editable: false), status)
        }
        let terminal: [String?] = [nil, "filed", "discarded", "expired", "unknown"]
        for status in terminal {
            XCTAssertFalse(canDiscardInboxItem(status, editable: true))
        }
    }

    func testAttentionCountAndProposalActionsMatchTheCanonicalTable() {
        XCTAssertEqual(inboxAttentionCount(InboxCountsOut(ready: 2, held: 1, failed: 1, processing: 5)), 4)
        XCTAssertEqual(inboxAttentionCount(InboxCountsOut(ready: 0, held: 0, failed: 0, processing: 3)), 0)
        XCTAssertEqual(inboxAttentionCount(InboxCountsOut(ready: 1, held: 2, failed: 3, processing: 9, paused: 4)), 10)
        XCTAssertEqual(inboxAttentionCount(nil), 0)
        let actions: [(String, Bool, [String])] = [
            ("new", false, ["add", "skip"]),
            ("new", true, ["add", "skip"]),
            ("reschedule", true, ["update", "add", "skip"]),
            ("reschedule", false, ["add", "skip"]),
            ("cancel", true, ["cancel", "skip"]),
            ("cancel", false, ["skip"]),
            ("weird", false, ["add", "skip"]),
        ]
        for (kind, matched, expected) in actions {
            XCTAssertEqual(proposalActions(kind: kind, matched: matched), expected, "\(kind)/\(matched)")
            XCTAssertEqual(defaultProposalAction(kind: kind, matched: matched), expected[0], "\(kind)/\(matched)")
        }
        XCTAssertEqual(proposalActionLabel("add", kind: "new", matched: false), "Add to calendar")
        XCTAssertEqual(proposalActionLabel("add", kind: "reschedule", matched: true), "Add as new")
        XCTAssertEqual(proposalActionLabel("add", kind: "reschedule", matched: false), "Add to calendar")
        XCTAssertEqual(proposalActionLabel("update", kind: "reschedule", matched: true), "Update this event")
        XCTAssertEqual(proposalActionLabel("cancel", kind: "cancel", matched: true), "Cancel this event")
        XCTAssertEqual(proposalActionLabel("skip", kind: "new", matched: false), "Skip")
        XCTAssertEqual(proposalActionLabel("weird", kind: "new", matched: false), "weird")
    }

    func testInboxDtosDecodeDefaultsAndEncodeThePrivateKey() throws {
        let json = """
        {"id":"i1","status":"ready","received_at":"2026-09-30T10:00:00Z",
         "expires_at":"2026-10-30T10:00:00Z",
         "parts":[{"part_id":"2","filename":"results.pdf","content_type":"application/pdf",
                   "kind":"attachment"}],
         "proposals":[{"proposal_id":"ics:3:0","kind":"new","date":"2026-10-14",
                       "confidence":1.0,"source":"ics"}]}
        """
        let d = try JSONDecoder().decode(InboxItemDetailOut.self, from: Data(json.utf8))
        XCTAssertFalse(d.is_private)
        XCTAssertEqual(d.body_text, "")
        XCTAssertEqual(d.parts.first?.lab_hint, 0)
        XCTAssertEqual(d.parts.first?.password_needed, false)
        XCTAssertNil(d.proposals.first?.time)
        let request = InboxFileRequest(member_id: "m1", keep_email: false, private: true, parts: [], appointments: [])
        let body = String(decoding: try JSONEncoder().encode(request), as: UTF8.self)
        XCTAssertTrue(body.contains("\"private\":true"))
        let skip = InboxFileAppointment(proposal_id: "txt:0", action: "skip")
        XCTAssertFalse(String(decoding: try JSONEncoder().encode(skip), as: UTF8.self).contains("event_id"))
    }

    // --- email in: fail-closed flag + the `email` document type ------------------------------

    func testEmailInIsOffUntilTheServerSaysOn() throws {
        XCTAssertFalse(operatorFlagValue([:], "email_in"))
        XCTAssertTrue(operatorFlagValue(["email_in": true], "email_in"))
        XCTAssertFalse(operatorFlagValue(["email_in": false], "email_in"))
        XCTAssertFalse(try session().flag("email_in"))
        XCTAssertTrue(try session(flags: ["email_in": true]).flag("email_in"))
        XCTAssertFalse(try session(flags: ["email_in": true], hidden: ["email_in"]).flag("email_in"))
    }

    func testEmailDocumentTypeLabelIconAndFilter() {
        XCTAssertEqual(prettyDocumentType("email"), "Email")
        XCTAssertEqual(documentTypeIcon("email"), "at")
        XCTAssertTrue(DOCUMENT_TYPE_FILTERS.contains { $0.0 == "email" && $0.1 == "Email" })
        XCTAssertEqual(DOCUMENT_TYPE_FILTERS.last?.0, "other")
        XCTAssertEqual(DOCUMENT_TYPE_FILTERS.dropLast().last?.0, "email")
    }

    func testAppointmentOverridesOmitUneditedFieldsAndEncodeClearedFieldsAsNull() throws {
        let untouched = InboxFileAppointment(proposal_id: "txt:0", action: "add")
        let omitted = try JSONDecoder().decode([String: JSONValue].self, from: JSONEncoder().encode(untouched))
        for field in ["event_id", "date", "time", "title", "location", "clear"] {
            XCTAssertNil(omitted[field], field)
        }
        let edited = InboxFileAppointment(
            proposal_id: "txt:0", action: "update", event_id: "e1", date: "2026-10-15",
            title: "Appointment", clear: ["time", "location"]
        )
        let encoded = try JSONEncoder().encode(edited)
        let fields = try JSONDecoder().decode([String: JSONValue].self, from: encoded)
        XCTAssertEqual(fields["time"], .null)
        XCTAssertEqual(fields["location"], .null)
        XCTAssertEqual(fields["date"], .string("2026-10-15"))
        XCTAssertEqual(fields["title"], .string("Appointment"))
        XCTAssertEqual(fields["event_id"], .string("e1"))
        XCTAssertNil(fields["clear"])
        XCTAssertEqual(try JSONDecoder().decode(InboxFileAppointment.self, from: encoded), edited)
    }

    func testFilingPasswordIsOptionalAndPreservedWhenSupplied() throws {
        let omitted = InboxFilePart(part_id: "2")
        let fields = try JSONDecoder().decode([String: JSONValue].self, from: JSONEncoder().encode(omitted))
        XCTAssertNil(fields["password"])
        let supplied = InboxFilePart(part_id: "2", password: "fake-password")
        XCTAssertEqual(try JSONDecoder().decode(InboxFilePart.self, from: JSONEncoder().encode(supplied)), supplied)
    }

    func testRefilledAppointmentOverrideWinsOverAPreviousClear() throws {
        let edited = InboxFileAppointment(
            proposal_id: "txt:0", action: "add", time: "10:30", location: "Clinic",
            clear: ["time", "location", "unexpected"]
        )
        let fields = try JSONDecoder().decode([String: JSONValue].self, from: JSONEncoder().encode(edited))
        XCTAssertEqual(fields["time"], .string("10:30"))
        XCTAssertEqual(fields["location"], .string("Clinic"))
        XCTAssertNil(fields["unexpected"])
        XCTAssertNil(fields["clear"])
    }

    func testEmailProvenanceDecodesOnEventsAndNotifications() throws {
        let event = try JSONDecoder().decode(EventOut.self, from: Data("""
        {"id":"e1","member_id":"m1","event_type":"appointment","scheduled_for":"2026-10-15",
         "status":"pending","title":"Appointment","document_id":"d1","external_uid_hash":"fake-hash"}
        """.utf8))
        XCTAssertEqual(event.document_id, "d1")
        XCTAssertEqual(event.external_uid_hash, "fake-hash")
        let notification = try JSONDecoder().decode(NotificationOut.self, from: Data("""
        {"id":"n1","kind":"inbox","inbound_message_id":"i1"}
        """.utf8))
        XCTAssertEqual(notification.inbound_message_id, "i1")
    }

    func testEmailPreviewFailedReadDoesNotBecomeUnsupported() async {
        let result = await loadDocumentPreview(
            read: { throw URLError(.notConnectedToInternet) },
            decode: { emailPreviewText(bytes: $0) }
        )
        guard case .fetchFailed? = result else { return XCTFail("Expected a retryable read failure") }
    }

    func testEmailPreviewCancellationDoesNotCallTheFallback() async {
        let read = Task {
            await loadDocumentPreview(
                read: {
                    do { try await Task.sleep(nanoseconds: 5_000_000_000) }
                    catch { throw URLError(.cancelled) }
                    return Data()
                },
                decode: { emailPreviewText(bytes: $0) }
            )
        }
        read.cancel()
        let result = await read.value
        XCTAssertNil(result)
    }

    // --- email in: "Add to your records" ----------------------------------
    // TWIN: web inbox.test.ts ↔ Android TwinLogicTest.kt — the vectors, verbatim.

    func testRecordsCopyIsVerbatim() {
        XCTAssertEqual(RECORDS_HEADING, "Add to your records")
        XCTAssertEqual(RECORDS_HINT, "Anything you add is saved when you file.")
        XCTAssertEqual(RECORDS_ADD, "Add")
        XCTAssertEqual(PRIVATE_RECORDS_NOTE, "Private items are filed as documents only.")
        XCTAssertEqual(LINKED_FILE_LABEL, "Linked file")
        XCTAssertEqual(EMAIL_FILE_LABEL, "This email")
        XCTAssertEqual(NO_FILE_LABEL, "No file")
        XCTAssertEqual(NO_FILE, "none")
    }

    func testLinkedFileVectors() {
        XCTAssertEqual(defaultLinkedFile(true, ["2"]), "2")
        XCTAssertEqual(defaultLinkedFile(true, []), "email")
        XCTAssertNil(defaultLinkedFile(false, []))
        XCTAssertEqual(defaultLinkedFile(false, ["2", "3"]), "2")
        XCTAssertNil(effectiveLinkedFile("none", true, ["2"]))
        XCTAssertEqual(effectiveLinkedFile("email", true, ["2"]), "email")
        XCTAssertEqual(effectiveLinkedFile("email", false, ["2"]), "2")
        XCTAssertEqual(effectiveLinkedFile("3", true, ["2"]), "2") // stale part falls back
        XCTAssertNil(effectiveLinkedFile(nil, false, []))
    }

    func testRecordMenuAndDraftCopyVectors() {
        let all = ["appointment", "claim", "expense", "medication"]
        XCTAssertEqual(recordMenuItems(all) { _ in true }.map(\.label), [
            "New appointment", "New insurance claim", "Update an insurance claim", "New expense",
            "Update an expense", "New medication", "Change a medication",
        ])
        let insuranceOff: (RecordKind) -> Bool = { $0 != .claim && $0 != .expense }
        XCTAssertEqual(recordMenuItems(all, insuranceOff).map(\.label),
                       ["New appointment", "New medication", "Change a medication"])
        XCTAssertEqual(recordMenuItems([]) { _ in true }, [])
        XCTAssertEqual(recordDraftTitle(.claim, .update), "Insurance claim update")
        XCTAssertEqual(draftRemoveLabel(recordDraftTitle(.expense, .create)), "Remove New expense")
        XCTAssertEqual(pickerEmpty(.medication, "Alex"), "No medications for Alex.")
    }

    func testRecordMenuOrderKindsAndTheRestOfTheCopyTable() {
        // The menu order is fixed whatever order the server lists its kinds in.
        let items = recordMenuItems(["medication", "expense", "claim", "appointment"]) { _ in true }
        XCTAssertEqual(items.map { "\($0.kind.rawValue)/\($0.op.rawValue)" }, [
            "appointment/create", "claim/create", "claim/update", "expense/create",
            "expense/update", "medication/create", "medication/update",
        ])
        // An appointment is core: no flag hides it. A kind this client doesn't know is ignored.
        XCTAssertEqual(recordMenuItems(["appointment", "claim", "medication"]) { _ in false }.map(\.label),
                       ["New appointment"])
        XCTAssertEqual(recordMenuItems(["prescription"]) { _ in true }, [])
        XCTAssertEqual(recordDraftTitle(.appointment, .create), "New appointment")
        XCTAssertEqual(recordDraftTitle(.claim, .create), "New insurance claim")
        XCTAssertEqual(recordDraftTitle(.expense, .create), "New expense")
        XCTAssertEqual(recordDraftTitle(.expense, .update), "Expense update")
        XCTAssertEqual(recordDraftTitle(.medication, .create), "New medication")
        XCTAssertEqual(recordDraftTitle(.medication, .update), "Medication change")
        XCTAssertEqual(draftEditLabel("New insurance claim"), "Edit New insurance claim")
        XCTAssertEqual(pickerTitle(.claim), "Which claim?")
        XCTAssertEqual(pickerTitle(.expense), "Which expense?")
        XCTAssertEqual(pickerTitle(.medication), "Which medication?")
        XCTAssertEqual(pickerEmpty(.claim, "Alex"), "No claims for Alex.")
        XCTAssertEqual(pickerEmpty(.expense, "Alex"), "No expenses for Alex.")
    }

    // The filing-polish vectors, identical in web inbox.test.ts and
    // Android TwinLogicTest.kt.
    func testRecordsPolishVectors() {
        XCTAssertEqual(RECORD_OTHER_PERSON, "That record is for someone else.")
        XCTAssertEqual(KEEP_FILE_LABEL, "Keep current file")
        XCTAssertEqual(pickerNoun(.claim), "claims")
        XCTAssertEqual(pickerNoun(.expense), "expenses")
        XCTAssertEqual(pickerNoun(.medication), "medications")
        XCTAssertEqual(pickerEmpty(.expense, "Alex"), "No expenses for Alex.")
        XCTAssertTrue(updateTargetFits(.claim, nil, "m1"))
        XCTAssertTrue(updateTargetFits(.claim, "m1", "m1"))
        XCTAssertFalse(updateTargetFits(.claim, "m2", "m1"))
        XCTAssertTrue(updateTargetFits(.expense, nil, "m1"))
        XCTAssertTrue(updateTargetFits(.medication, "m1", "m1"))
        XCTAssertFalse(updateTargetFits(.medication, nil, "m1"))
        XCTAssertFalse(updateTargetFits(.medication, "m2", "m1"))
        XCTAssertEqual(noFileLabel(false, false), "No file")
        XCTAssertEqual(noFileLabel(false, true), "No file")
        XCTAssertEqual(noFileLabel(true, false), "No file")
        XCTAssertEqual(noFileLabel(true, true), "Keep current file")
    }

    // The record-draft vectors, identical in web inbox.test.ts and android
    // TwinLogicTest.kt. Outputs compare as maps: key order is not asserted.
    func testChangedFieldsVectors() throws {
        func json(_ s: String) throws -> [String: JSONValue] {
            try JSONDecoder().decode([String: JSONValue].self, from: Data(s.utf8))
        }
        func check(_ vector: String, _ record: String, _ body: String, _ expected: String) throws {
            XCTAssertEqual(changedFields(try json(record), try json(body)), try json(expected), vector)
        }
        try check(
            "V1",
            #"{"id":"c1","provider":"City Hospital","status":"submitted","billed_amount":240,"currency":"USD"}"#,
            #"{"provider":"City Hospital","status":"paid","billed_amount":240,"currency":"USD"}"#,
            #"{"status":"paid"}"#
        )
        try check("V2", #"{"billed_amount":240,"policy_id":"p1"}"#, #"{"billed_amount":null,"policy_id":null}"#,
                  #"{"billed_amount":null,"policy_id":null}"#)
        try check("V3", #"{"notes":null}"#, #"{"notes":""}"#, "{}")
        try check("V4", #"{"claim_number":"A1"}"#, #"{"claim_number":""}"#, #"{"claim_number":""}"#)
        try check("V5", #"{"amount":40}"#, #"{"amount":40.0}"#, "{}")
        try check(
            "V6",
            #"{"schedule":{"pattern":"daily","slots":[{"time":"08:00","label":null}],"tz":null}}"#,
            #"{"schedule":{"slots":[{"time":"08:00"}],"pattern":"daily"}}"#,
            "{}"
        )
        try check("V7", #"{"reminder_times":["08:00","20:00"]}"#, #"{"reminder_times":["20:00","08:00"]}"#,
                  #"{"reminder_times":["20:00","08:00"]}"#)
        try check(
            "V8",
            #"{"member_id":"m1","document_id":"d1","exclude_from_processing":true,"name":"Metformin"}"#,
            #"{"member_id":"m2","document_id":null,"exclude_from_processing":false,"name":"Metformin"}"#,
            "{}"
        )
        try check("V9", #"{"dose":500}"#, #"{"dose":"500"}"#, #"{"dose":"500"}"#)
        try check("V10", #"{"id":"s1","created_at":"2026-10-01T00:00:00Z","name":"A"}"#, #"{"name":"B"}"#, #"{"name":"B"}"#)
        try check("V11", "{}", #"{"currency":"EUR"}"#, #"{"currency":"EUR"}"#)
        // A cleared field stays an explicit null in the change set, so it reaches the wire.
        XCTAssertEqual(changedFields(try json(#"{"notes":"Old"}"#), try json(#"{"notes":null}"#))["notes"], .null)
    }

    func testNothingToChangeAndPrivateMedicationCopyAndVectors() {
        XCTAssertEqual(NOTHING_TO_CHANGE, "Nothing to change")
        XCTAssertEqual(PRIVATE_MEDICATIONS_NOTE, "Private medications aren't listed. Change them from Medications.")
        XCTAssertTrue(changesNothing(.medication, [:], nil))
        // A medication change links no file, so a linked-file value never rescues an empty change.
        XCTAssertTrue(changesNothing(.medication, [:], "email"))
        XCTAssertFalse(changesNothing(.medication, ["dose": .number(2)], nil))
        XCTAssertFalse(changesNothing(.claim, [:], "email"))
        XCTAssertTrue(changesNothing(.claim, [:], nil))
        XCTAssertFalse(changesNothing(.expense, ["notes": .null], nil))
        XCTAssertFalse(changesNothing(.expense, [:], "1.2"))
    }

    func testDraftFitsVectors() {
        func claim(_ owner: String?) -> RecordDraft {
            .claimUpdate(key: "c", target: InsuranceClaimOut(id: "c1", member_id: owner, status: "submitted"), changes: [:])
        }
        func medication(_ owner: String) -> RecordDraft {
            .medicationChange(key: "g", target: SupplementOut(id: "s1", member_id: owner, name: "Metformin"), changes: [:])
        }
        XCTAssertTrue(draftFits(claim("m1"), "m1"))
        XCTAssertTrue(draftFits(claim(nil), "m1"))
        XCTAssertFalse(draftFits(claim("m2"), "m1"))
        // `draftFits(medicationChange(target null), "m1") == false`: SupplementOut.member_id is not
        // optional here, so no such target can be made; the rule it rests on is pinned instead.
        XCTAssertFalse(updateTargetFits(.medication, nil, "m1"))
        XCTAssertTrue(draftFits(medication("m1"), "m1"))
        let creates: [RecordDraft] = [
            .newAppointment(key: "a", body: InboxFileNewAppointment(date: "2026-10-20", title: "Dr Shah")),
            .newClaim(key: "b", body: InsuranceClaimCreate(member_id: "m2")),
            .newExpense(key: "d", body: MedicalExpenseCreate(member_id: "m2", expense_date: "2026-10-01", amount: 1)),
            .newMedication(key: "f", body: SupplementCreate(member_id: "m2", name: "Metformin")),
        ]
        for create in creates { XCTAssertTrue(draftFits(create, "m1"), "\(create.kind.rawValue) create") }
    }

    func testRecordFilingFieldsAreOptionalFromAnOlderServer() throws {
        let item = """
        {"id":"i1","status":"ready","received_at":"2026-10-01T12:00:00Z","expires_at":"2026-10-31T12:00:00Z"
        """
        // No `can_add`: an older server would drop records and still say "Filed".
        XCTAssertNil(try JSONDecoder().decode(InboxItemDetailOut.self, from: Data((item + "}").utf8)).can_add)
        XCTAssertEqual(
            try JSONDecoder().decode(InboxItemDetailOut.self, from: Data((item + #","can_add":["appointment","claim"]}"#).utf8)).can_add,
            ["appointment", "claim"]
        )
        let older = try JSONDecoder().decode(InboxFileResult.self, from: Data(#"{"document_ids":["d1"],"event_ids":[]}"#.utf8))
        XCTAssertNil(older.claim_ids)
        XCTAssertNil(older.expense_ids)
        XCTAssertNil(older.supplement_ids)
        let result = try JSONDecoder().decode(InboxFileResult.self, from: Data("""
        {"collection_id":null,"document_ids":[],"event_ids":["e1"],"claim_ids":["c1"],"expense_ids":["x1"],"supplement_ids":["s1"]}
        """.utf8))
        XCTAssertEqual(result.claim_ids, ["c1"])
        XCTAssertEqual(result.expense_ids, ["x1"])
        XCTAssertEqual(result.supplement_ids, ["s1"])
        // A request always carries the four record lists, empty by default.
        let body = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(InboxFileRequest(member_id: "m1"))) as? [String: Any])
        for list in ["new_appointments", "claims", "expenses", "medications"] {
            XCTAssertEqual((body[list] as? [Any])?.count, 0, list)
        }
    }

    func testNestedRecordBodiesKeepTheirWireShape() throws {
        // A medication change set keeps its explicit-null clears inside `update`, as PATCH.
        let change: [String: JSONValue] = ["dose_unit": .string("mg"), "notes": .null]
        let medication = try JSONDecoder().decode(
            [String: JSONValue].self, from: JSONEncoder().encode(InboxFileMedication(supplement_id: "s1", update: change))
        )
        XCTAssertEqual(medication["supplement_id"], .string("s1"))
        XCTAssertNil(medication["create"])
        XCTAssertEqual(medication["update"]?.objectValue?["notes"], .null)
        XCTAssertEqual(medication["update"]?.objectValue?["dose_unit"], .string("mg"))
        XCTAssertNil(medication["update"]?.objectValue?["brand"])
        let claim = try JSONDecoder().decode([String: JSONValue].self, from: JSONEncoder().encode(
            InboxFileClaim(file: "2", create: InsuranceClaimCreate(provider: "Fixture clinic", status: "submitted"))
        ))
        XCTAssertEqual(claim["file"], .string("2"))
        XCTAssertNil(claim["claim_id"])
        XCTAssertNil(claim["update"])
        XCTAssertEqual(claim["create"]?.objectValue?["provider"], .string("Fixture clinic"))
        XCTAssertNil(claim["create"]?.objectValue?["member_id"])
        // A claim or expense change set goes the same way: its clears as nulls, nothing else added.
        let update = try JSONDecoder().decode([String: JSONValue].self, from: JSONEncoder().encode(
            InboxFileExpense(expense_id: "x1", update: ["paid_to": .null, "amount": .number(25)])
        ))
        XCTAssertEqual(update["update"], .object(["paid_to": .null, "amount": .number(25)]))
        XCTAssertNil(update["file"])
        let appointment = try JSONDecoder().decode([String: JSONValue].self, from: JSONEncoder().encode(
            InboxFileNewAppointment(date: "2026-10-20", title: "Fixture visit")
        ))
        XCTAssertEqual(appointment, ["date": .string("2026-10-20"), "title": .string("Fixture visit")])
    }

    func testSleepSourceLabelIsOneRuleOnEverySurface() {
        XCTAssertNil(sleepSourceLabel("manual", nil))
        XCTAssertNil(sleepSourceLabel("manual", "Oura"))
        XCTAssertEqual(sleepSourceLabel("device", "Oura"), "Device · Oura")
        XCTAssertEqual(sleepSourceLabel("health_app", "Polar"), "Health app · Polar")
        XCTAssertEqual(sleepSourceLabel("health_app", nil), "Health app")
    }

    // 2026-11-12 AI assistants: a reading an assistant logged names it, never "assistant".
    // TWIN: web schedule.test.ts ↔ Android TwinLogicTest.kt.
    func testAssistantSourceLabelNamesTheAssistant() {
        XCTAssertEqual(sourceLabel("assistant", nil, "Claude (claude.ai)"), "Assistant · Claude (claude.ai)")
        XCTAssertEqual(sourceLabel("assistant", nil), "Assistant")
    }

    // --- Hubs (twins: web/src/lib/hubs.test.ts ↔ android TwinLogicTest.kt `// Hubs`) ---------------
    // Vectors copied VERBATIM from the hubs plan (incl. its
    // additions). The three suites must hold the same cases — change the index first.
    private let hubTestWindow = #"{"start":"2026-06-30T00:00:00Z","end":"2026-09-28T00:00:00Z","preset":"90d"}"#

    private func hubResult(_ kind: String, status: String = "ok", reason: String? = nil,
                           fields: String = "", window: String? = nil) -> TileResult {
        let reasonJson = reason.map { #","reason":"\#($0)""# } ?? ""
        let json = #"{"tile_id":"t","kind":"\#(kind)","status":"\#(status)""# + reasonJson +
            #","window":\#(window ?? hubTestWindow)\#(fields)}"#
        return try! JSONDecoder().decode(TileResult.self, from: Data(json.utf8))
    }

    func test_hubs_t1_breakpoints_and_columns() {
        XCTAssertEqual("desktop", hubBreakpoint(1024))
        XCTAssertEqual("tablet", hubBreakpoint(1023))
        XCTAssertEqual("tablet", hubBreakpoint(600))
        XCTAssertEqual("phone", hubBreakpoint(599))
        XCTAssertEqual(HubColumns(columns: 4, span: 2), hubColumns("half", "desktop"))
        XCTAssertEqual(HubColumns(columns: 2, span: 1), hubColumns("quarter", "tablet"))
        XCTAssertEqual(HubColumns(columns: 1, span: 1), hubColumns("full", "phone"))
        // A missing width reads as half.
        XCTAssertEqual(HubColumns(columns: 4, span: 2), hubColumns(nil, "desktop"))
        // The full table.
        XCTAssertEqual(HubColumns(columns: 4, span: 1), hubColumns("quarter", "desktop"))
        XCTAssertEqual(HubColumns(columns: 4, span: 4), hubColumns("full", "desktop"))
        XCTAssertEqual(HubColumns(columns: 2, span: 1), hubColumns("half", "tablet"))
        XCTAssertEqual(HubColumns(columns: 2, span: 2), hubColumns("full", "tablet"))
        XCTAssertEqual(HubColumns(columns: 1, span: 1), hubColumns("quarter", "phone"))
        XCTAssertEqual(HubColumns(columns: 1, span: 1), hubColumns("half", "phone"))
    }

    func test_hubs_t2_tile_status_messages() {
        XCTAssertEqual(
            "Not enough overlapping days yet — 9 of 14.",
            tileStatusMessage("insufficient", "not_enough_days", TileDetail(have: 9, need: 14))
        )
        XCTAssertNil(tileStatusMessage("ok", nil, nil))
        XCTAssertEqual("This journal is private.", tileStatusMessage("forbidden", "journal_private", nil))
        XCTAssertEqual("Not enough data yet.", tileStatusMessage("insufficient", "not_enough_days", nil))
        // The full table.
        XCTAssertNil(tileStatusMessage("client", "anything", nil))
        XCTAssertEqual("No data in this window yet.", tileStatusMessage("empty", nil, nil))
        XCTAssertEqual("No data in this window yet.", tileStatusMessage("empty", "window_too_long", nil))
        XCTAssertEqual(
            "Not enough readings to compare yet — 3 of 5.",
            tileStatusMessage("insufficient", "not_enough_readings", TileDetail(have: 3, need: 5))
        )
        XCTAssertEqual("Not enough data yet.", tileStatusMessage("insufficient", nil, nil))
        XCTAssertEqual("Only available for windows up to 90 days.", tileStatusMessage("unavailable", "window_too_long", nil))
        XCTAssertEqual(
            "Too much data for this window — choose a shorter one.",
            tileStatusMessage("unavailable", "too_much_data", nil)
        )
        XCTAssertEqual(
            "Still preparing long-range data — try a shorter window.",
            tileStatusMessage("unavailable", "rollups_incomplete", nil)
        )
        XCTAssertEqual(
            "Something this tile uses no longer exists.",
            tileStatusMessage("unavailable", "reference_missing", nil)
        )
        XCTAssertEqual("This tile couldn't be loaded.", tileStatusMessage("unavailable", "internal_error", nil))
        XCTAssertEqual("This tile couldn't be loaded.", tileStatusMessage("unavailable", nil, nil))
        XCTAssertEqual("Hidden because it's marked private.", tileStatusMessage("forbidden", "private_item", nil))
        XCTAssertEqual("You don't have access to this.", tileStatusMessage("forbidden", nil, nil))
        XCTAssertEqual(
            "No reference range is set for this series.",
            tileStatusMessage("unavailable", "no_reference_band", nil)
        )
        // An unknown status falls back to the `unavailable` default.
        XCTAssertEqual("This tile couldn't be loaded.", tileStatusMessage("pending", "window_too_long", nil))
    }

    func test_hubs_t3_correlation_strength_labels() {
        XCTAssertEqual("Moderate positive link", correlationStrengthLabel("moderate", "positive", false))
        XCTAssertEqual("Strong negative link", correlationStrengthLabel("strong", "negative", false))
        XCTAssertEqual("No clear link", correlationStrengthLabel("strong", "positive", true))
        XCTAssertEqual("No clear link", correlationStrengthLabel("none", "none", false))
        XCTAssertEqual("Weak positive link", correlationStrengthLabel("weak", "positive", false))
        XCTAssertEqual("An association, not a cause.", CORRELATION_CAPTION)
    }

    func test_hubs_t4_tile_kind_labels_and_groups() {
        XCTAssertEqual(
            [
                TileKindGroup(label: "At a glance", kinds: ["stat", "chart", "adherence", "lab_trend", "sleep", "mood", "appointments", "note"]),
                TileKindGroup(label: "Analysis", kinds: ["overlay", "correlation", "compare"]),
                TileKindGroup(
                    label: "Condition panels",
                    kinds: ["glucose", "insulin", "carbs", "triggers", "stand_test", "episodes", "assessment",
                            "documents", "screening", "medications"]
                ),
            ],
            TILE_KIND_GROUPS
        )
        XCTAssertEqual(
            [
                "stat": "Number", "chart": "Chart", "adherence": "Adherence", "lab_trend": "Lab trend",
                "sleep": "Sleep", "mood": "Mood", "appointments": "Appointments", "note": "Note",
                "overlay": "Overlay chart", "correlation": "Correlation", "compare": "Compare periods",
                "glucose": "Glucose (time in range)", "insulin": "Insulin", "carbs": "Carbs",
                "triggers": "Trigger finder", "stand_test": "Stand test", "episodes": "Episodes",
                "assessment": "Questionnaire scores", "documents": "Documents", "screening": "Screening",
                "medications": "Medications",
            ],
            TILE_KIND_LABELS
        )
        XCTAssertEqual(Set(["overlay", "correlation", "compare"]), ANALYSIS_KINDS)
    }

    func test_hubs_t5_tile_descriptions() {
        XCTAssertEqual(
            "Weight: 82 kg",
            tileDescription("stat", "Weight", hubResult("stat", fields: #","stat":{"stat":"latest","value":82.0,"unit":"kg"}"#))
        )
        XCTAssertEqual(
            "Blood pressure: 120/80 mmHg",
            tileDescription(
                "stat", "Blood pressure",
                hubResult("stat", fields: #","stat":{"stat":"latest","value":120.0,"value2":80.0,"unit":"mmHg"}"#)
            )
        )
        XCTAssertEqual(
            "Sleep vs mood: Moderate positive link, r = 0.42, 38 days.",
            tileDescription(
                "correlation", "Sleep vs mood",
                hubResult("correlation", fields: #","correlation":{"x_label":"Sleep","y_label":"Mood","n":38,"r":0.4234,"likely_chance":false,"strength":"moderate","direction":"positive","day_basis":"local"}"#)
            )
        )
        // Any non-ok status reads "{title}: {tileStatusMessage}".
        XCTAssertEqual(
            "Mood: This journal is private.",
            tileDescription("mood", "Mood", hubResult("mood", status: "forbidden", reason: "journal_private"))
        )
        // Other ok kinds read as their title.
        XCTAssertEqual("Sleep", tileDescription("sleep", "Sleep", hubResult("sleep")))
        // A `client` status's description is its title.
        XCTAssertEqual("Glucose", tileDescription("glucose", "Glucose", hubResult("glucose", status: "client")))
    }

    func test_hubs_t5_chart_and_overlay_descriptions() {
        // Window days = the preset's days, or elapsed rounded days of a
        // custom window; `all` renders as "all time".
        let glucose = #","series":{"series":[{"ref":{"domain":"measurement","key":"blood_glucose"},"label":"Blood glucose","grain":"hour"}]}"#
        XCTAssertEqual(
            "Glucose: Blood glucose, hourly ranges over 90 days.",
            tileDescription("chart", "Glucose", hubResult("chart", fields: glucose))
        )
        let sugarAndCarbs = #","series":{"series":[{"ref":{"domain":"measurement","key":"blood_glucose"},"label":"Blood glucose","grain":"day"},{"ref":{"domain":"nutrition","key":"carbs_g"},"label":"Carbs","grain":"day"}]}"#
        let allTime = #"{"start":"2019-01-01T00:00:00Z","end":"2026-09-28T00:00:00Z","preset":"all"}"#
        XCTAssertEqual(
            "Sugar & carbs: Blood glucose, Carbs, daily values over all time.",
            tileDescription("overlay", "Sugar & carbs", hubResult("overlay", fields: sugarAndCarbs, window: allTime))
        )
        // Custom window: elapsed duration rounded to 31 whole days.
        let january = #"{"start":"2026-01-01T00:00:00Z","end":"2026-01-31T23:59:59Z"}"#
        XCTAssertEqual(
            "Glucose: Blood glucose, hourly ranges over 31 days.",
            tileDescription("chart", "Glucose", hubResult("chart", fields: glucose, window: january))
        )
    }

    func test_hubs_t5_custom_windows_use_elapsed_rounded_days() {
        let daily = #","series":{"series":[{"ref":{"domain":"measurement","key":"blood_glucose"},"label":"Blood glucose","grain":"day"}]}"#
        // Verbatim P6 vectors: Zurich, New York across DST, and one UTC day.
        for (window, expected) in [
            (#"{"start":"2025-12-31T23:00:00Z","end":"2026-01-31T22:59:59.999999Z"}"#,
             "Glucose: Blood glucose, daily values over 31 days."),
            (#"{"start":"2026-03-01T05:00:00Z","end":"2026-04-01T03:59:59.999999Z"}"#,
             "Glucose: Blood glucose, daily values over 31 days."),
            (#"{"start":"2026-01-01T00:00:00Z","end":"2026-01-01T23:59:59.999999Z"}"#,
             "Glucose: Blood glucose, daily values over 1 days."),
        ] {
            XCTAssertEqual(expected, tileDescription("chart", "Glucose", hubResult("chart", fields: daily, window: window)))
        }
        XCTAssertEqual(1_769_900_399_999, hubInstantMs("2026-01-31T22:59:59.999999Z"))
    }

    func test_hubs_builder_uses_the_shared_fail_closed_operator_rule() {
        XCTAssertFalse(operatorFlagValue([:], "hub_builder"))
        XCTAssertTrue(operatorFlagValue(["hub_builder": true], "hub_builder"))
        XCTAssertFalse(operatorFlagValue(["hub_builder": false], "hub_builder"))
    }

    func test_hubs_t5_rounding_is_half_away_from_zero() {
        // -0.425 → -0.43, 0.425 → 0.43, 82.45 → 82.5.
        XCTAssertEqual("-0.43", hubFixed(-0.425, 2))
        XCTAssertEqual("0.43", hubFixed(0.425, 2))
        XCTAssertEqual("82.5", hubNumber(82.45))
        XCTAssertEqual("-82.5", hubNumber(-82.45))
        XCTAssertEqual(
            "Weight: 82.5 kg",
            tileDescription("stat", "Weight", hubResult("stat", fields: #","stat":{"stat":"latest","value":82.45,"unit":"kg"}"#))
        )
        XCTAssertEqual(
            "Steps vs sleep: Weak negative link, r = -0.43, 20 days.",
            tileDescription(
                "correlation", "Steps vs sleep",
                hubResult("correlation", fields: #","correlation":{"x_label":"Steps","y_label":"Sleep","n":20,"r":-0.425,"likely_chance":false,"strength":"weak","direction":"negative","day_basis":"utc"}"#)
            )
        )
    }

    func test_hubs_t6_editor_copy() {
        XCTAssertEqual("Customize", HubCopy.CUSTOMIZE)
        XCTAssertEqual("Done", HubCopy.DONE)
        XCTAssertEqual("Add tile", HubCopy.ADD_TILE)
        XCTAssertEqual("Save", HubCopy.SAVE)
        XCTAssertEqual("Cancel", HubCopy.CANCEL)
        XCTAssertEqual("Remove tile", HubCopy.REMOVE_TILE)
        XCTAssertEqual("Move up", HubCopy.MOVE_UP)
        XCTAssertEqual("Move down", HubCopy.MOVE_DOWN)
        XCTAssertEqual("Size", HubCopy.SIZE)
        XCTAssertEqual("Share", HubCopy.SHARE)
        XCTAssertEqual("Print", HubCopy.PRINT)
        XCTAssertEqual("New hub", HubCopy.NEW_HUB)
        XCTAssertEqual("Start from a template", HubCopy.START_FROM_TEMPLATE)
        XCTAssertEqual("Add your first tile", HubCopy.ADD_FIRST_TILE)
        XCTAssertEqual("Hide this hub", HubCopy.HIDE_HUB)
        XCTAssertEqual("Show hidden hubs", HubCopy.SHOW_HIDDEN)
        XCTAssertEqual("Revert to template", HubCopy.REVERT_TO_TEMPLATE)
        XCTAssertEqual("Someone else changed this hub", HubCopy.CONFLICT_TITLE)
        XCTAssertEqual("Load theirs", HubCopy.LOAD_THEIRS)
        XCTAssertEqual("Keep mine", HubCopy.KEEP_MINE)
        XCTAssertEqual("Left out of the shared view", HubCopy.LEFT_OUT)
        XCTAssertEqual("Journals are never shared", HubCopy.DROP_JOURNAL)
        XCTAssertEqual("Marked private", HubCopy.DROP_PRIVATE)
        XCTAssertEqual(
            "This hub contains information from a private condition and cannot be shared.",
            HubCopy.SHARE_BLOCKED
        )
        XCTAssertEqual("Editing needs a connection.", HubCopy.OFFLINE)
        XCTAssertEqual("Own window", HubCopy.OWN_WINDOW)
        XCTAssertEqual("Edit tile", HubCopy.EDIT_TILE)
        XCTAssertEqual("Delete hub", HubCopy.DELETE_HUB)
        XCTAssertEqual("Show this hub", HubCopy.SHOW_THIS_HUB)
        XCTAssertEqual("Hub name", HubCopy.HUB_NAME)
        XCTAssertEqual("Quarter width", HubCopy.WIDTH_QUARTER)
        XCTAssertEqual("Half width", HubCopy.WIDTH_HALF)
        XCTAssertEqual("Full width", HubCopy.WIDTH_FULL)
        XCTAssertEqual("Short", HubCopy.HEIGHT_SHORT)
        XCTAssertEqual("Tall", HubCopy.HEIGHT_TALL)
        XCTAssertEqual("Latest", HubCopy.STAT_LATEST)
        XCTAssertEqual("Average", HubCopy.STAT_MEAN)
        XCTAssertEqual("Lowest", HubCopy.STAT_MIN)
        XCTAssertEqual("Highest", HubCopy.STAT_MAX)
        XCTAssertEqual("Count", HubCopy.STAT_COUNT)
        XCTAssertEqual("In range", HubCopy.STAT_IN_RANGE)
        XCTAssertEqual("Previous period", HubCopy.COMPARE_PREVIOUS)
        XCTAssertEqual("Custom periods", HubCopy.COMPARE_CUSTOM)
        XCTAssertEqual("Before and after a change", HubCopy.COMPARE_REGIMEN)
        XCTAssertEqual("Before", HubCopy.BEFORE)
        XCTAssertEqual("After", HubCopy.AFTER)
        XCTAssertEqual("Same day", HubCopy.LAG_SAME_DAY)
        XCTAssertEqual("Next day", HubCopy.LAG_NEXT_DAY)
        XCTAssertEqual("Days are counted in your time zone.", HubCopy.DAY_BASIS_LOCAL)
        XCTAssertEqual("Days are counted in UTC.", HubCopy.DAY_BASIS_UTC)
        XCTAssertEqual("Each day is paired with the next day's Mood.", HubCopy.lagSentence("Mood"))
        XCTAssertEqual("Episodes", HubCopy.MARKER_EPISODES)
        XCTAssertEqual("Medication changes", HubCopy.MARKER_REGIMEN)
        XCTAssertEqual("Chart notes", HubCopy.MARKER_NOTES)
    }

    func testNullableBucketIsAGapAndNeverAZero() {
        let missing = MeasurementDailyOut(member_id: "m", metric_type: "blood_glucose", day: "2026-10-25", count: 0, n_total: 1, excluded_unconvertible: 1, unavailable_reason: "no_convertible_values", mean: nil, min: nil, max: nil, total: nil)
        XCTAssertNil(bucketToPoint(missing))
        XCTAssertNil(bucketToBand(missing))
        XCTAssertNil(bucketWeightedMean([missing]))
        var incomplete = missing
        incomplete.count = 1
        incomplete.unavailable_reason = nil
        incomplete.mean = 5
        incomplete.min = 4
        incomplete.max = 6
        XCTAssertNil(bucketToPoint(incomplete))
        XCTAssertNil(bucketWeightedMean([incomplete]))
    }
    func test_overnight_samples_and_resp_average_are_canonical() {
        let start=measuredMillis("2026-10-16T00:00:00Z"),win=NightWindow(start:measuredMillis("2026-10-16T00:00:00Z"),end:measuredMillis("2026-10-16T01:00:00Z"))
        let rows:[MeasurementOut]=[12.0,18.0,999.0].enumerated().map { i,v in MeasurementOut(id:"resp\(i)",member_id:"p",metric_type:"respiratory_rate",unit:i == 0 ? "/min" : i == 1 ? nil : "cups",measured_at:"2026-10-16T00:0\(i+1):00Z",value:v,canonical_value:i<2 ? v : nil,canonical_unit:i<2 ? "/min" : nil,canonical_status:i<2 ? "ready" : "unconvertible",canonical_version:1) }
        let samples=samplesInWindow(rows,win)
        XCTAssertEqual(samples.map { $0.value },[12,18]); XCTAssertEqual(samples.reduce(0) { $0+$1.value }/Double(samples.count),15)
        XCTAssertTrue(samplesInWindow([rows.last!],NightWindow(start:start,end:start+3600000)).isEmpty)
    }

}


// TWIN: Android ui/LabPanelDetailTest.kt; web LabResultsCard/ReportView read regressions.
extension TwinLogicTests {
    func testLabDisplayRetainsSourcePrecisionUnitsAndFlag() {
        var result = LabResultOut(id: "a", analyte: "hba1c",
            value: convertLabValue("hba1c", 62, "mmol/mol", "%"),
            unit: "%", ref_low: 4.05, ref_high: 6.45, flag: "critical_low")
        let before = result
        XCTAssertEqual(labValue(result, "en-GB"), "7.8 % ‼")
        let format: (Double) -> String = { formatLabValue("hba1c", $0, "%", locale: "en-GB") }
        XCTAssertEqual(bandCaptions("reference range", (4.05, 6.45), nil, false, " %", format), ["reference range 4.1–6.5 %"])
        XCTAssertTrue(chartDescription(.day, false, 2, nil, false, 7.8229801445694935, 8.05, nil, format).contains("range 7.8–8.1"))
        XCTAssertEqual(result, before)
        result.value = 62; result.unit = "mmol/mol"
        XCTAssertEqual(labValue(result, "en-GB"), "62 mmol/mol ‼")
        result.value = nil; result.value_text = "Not detected <0.004"; result.unit = nil
        XCTAssertEqual(labValue(result, "en-GB"), "Not detected <0.004 ‼")
        result.value = 0; result.unit = "%"
        XCTAssertEqual(labValue(result, "en-GB"), "0.0 % ‼")
    }

    func testHubResolvedCapabilityAndPresentation() {
        for readiness in ["pending", "error", "resolved"] {
            for editable in [false, true] { for builder in [false, true] {
                XCTAssertEqual(hubCanBuild(editable, builder, readiness), readiness == "resolved" && editable && builder)
            } }
        }
        XCTAssertEqual(hubEmptyListMessage("Maya Ellison", false, false), "No hubs for Maya Ellison yet.")
        XCTAssertEqual(hubEmptyListMessage("Maya Ellison", true, false), "No hubs for Maya Ellison yet. Add a supported ongoing condition to see its dashboard.")
        XCTAssertEqual(hubEmptyListMessage("Maya Ellison", true, true), "No hubs for Maya Ellison yet. Start from a condition template or build your own dashboard.")
        XCTAssertEqual(tilePresentationState(nil, true, false, nil), "loading")
        XCTAssertEqual(tilePresentationState(nil, false, true, nil), "error")
        XCTAssertEqual(tilePresentationState(nil, false, false, nil), "unavailable")
        XCTAssertEqual(tilePresentationState("forbidden", false, false, false), "unavailable")
        XCTAssertEqual(tilePresentationState("forbidden", false, true, true), "unavailable")
        XCTAssertEqual(tilePresentationState("unavailable", false, false, false), "unavailable")
        XCTAssertEqual(tilePresentationState("insufficient", false, false, false), "unavailable")
        XCTAssertEqual(tilePresentationState("future_status", false, false, false), "unavailable")
        XCTAssertEqual(tilePresentationState("empty", false, false, false), "empty")
        XCTAssertEqual(tilePresentationState("ok", false, false, true), "populated")
        XCTAssertEqual(tilePresentationState("ok", false, false, false), "empty")
        XCTAssertEqual(tilePresentationState("ok", false, false, nil), "unavailable")
        XCTAssertEqual(tilePresentationState("client", true, false, nil), "loading")
        XCTAssertEqual(tilePresentationState("client", false, true, true), "error")
        XCTAssertEqual(tilePresentationState("client", false, false, false), "empty")
        XCTAssertEqual(tilePresentationState("client", false, false, true), "populated")
        XCTAssertEqual(tilePresentationState("client", false, false, nil), "loading")
        XCTAssertEqual(tilePresentationState("empty", true, true, false), "error")
        XCTAssertEqual(hubUsesConfiguredHeight("loading", false), false)
        XCTAssertTrue(hubUsesConfiguredHeight("loading", true))
        XCTAssertEqual(hubUsesConfiguredHeight("error", false), false)
        XCTAssertTrue(hubUsesConfiguredHeight("error", true))
        XCTAssertEqual(hubUsesConfiguredHeight("unavailable", false), false)
        XCTAssertTrue(hubUsesConfiguredHeight("unavailable", true))
        XCTAssertEqual(hubUsesConfiguredHeight("empty", false), false)
        XCTAssertTrue(hubUsesConfiguredHeight("empty", true))
        XCTAssertEqual(hubUsesConfiguredHeight("populated", false), true)
        XCTAssertTrue(hubUsesConfiguredHeight("populated", true))
        XCTAssertEqual(HubCopy.INDEX_READ, "Dashboards for your recorded conditions, with related readings, results and documents.")
        XCTAssertEqual(HubCopy.INDEX_BUILD, "Start from a condition template or build your own dashboard.")
        XCTAssertEqual(HubCopy.FIRST_HUB_TITLE, "Build your first hub")
        XCTAssertEqual(HubCopy.FIRST_HUB_BODY, "Start from a condition template or build your own dashboard.")
        XCTAssertEqual(HubCopy.EMPTY_HUB_TITLE, "This hub has no tiles yet")
        XCTAssertEqual(HubCopy.EMPTY_BUILD_BODY, "Add available readings, results and panels, or start from a condition template.")
        XCTAssertEqual(HubCopy.EMPTY_LIST_READ, "No hubs for {person} yet.")
        XCTAssertEqual(HubCopy.EMPTY_LIST_EDIT, "No hubs for {person} yet. Add a supported ongoing condition to see its dashboard.")
        XCTAssertEqual(HubCopy.EMPTY_LIST_BUILD, "No hubs for {person} yet. Start from a condition template or build your own dashboard.")
        XCTAssertEqual(HubCopy.ALL_HIDDEN, "All hubs for {person} are hidden.")
        XCTAssertEqual(HubCopy.NO_VISIBLE_TILES, "No tiles are available in this view.")
        XCTAssertEqual(HubCopy.MORE_READ, "Dashboards are available for supported recorded conditions.")
        XCTAssertEqual(HubCopy.MORE_EDIT, "Add a supported ongoing condition for {person} to see its dashboard.")
        XCTAssertEqual(HubCopy.ADD_CONDITION, "Add condition for {person}")
        XCTAssertEqual(HubCopy.BLANK_HUB_BODY, "Name this dashboard, then add the available tiles you want.")
        XCTAssertEqual(HubCopy.TEMPLATE_BODY, "The template is a starting layout. You can customize its available tiles.")
        XCTAssertEqual(HubCopy.TEMPLATE_DEFAULT_NAME, "This dashboard will be called “{title}”.")
        XCTAssertEqual(HubCopy.NO_SELECTABLE_ITEMS, "No items are available to select.")
        XCTAssertEqual(HubCopy.LOADING_CHOICES, "Loading available data…")
        XCTAssertEqual(HubCopy.CHOICES_READ_ERROR, "Couldn't load available data.")
        XCTAssertEqual(HubCopy.PANEL_SETTINGS, "This panel uses available recorded data for this person.")
        XCTAssertEqual(HubCopy.LOADING_TEMPLATES, "Loading templates…")
        XCTAssertEqual(HubCopy.TEMPLATES_READ_ERROR, "Couldn't load the templates.")
        XCTAssertEqual(HubCopy.NO_TEMPLATES, "No templates are available.")
        XCTAssertEqual(HubCopy.LOADING_TILE, "Loading this tile…")
        XCTAssertEqual(HubCopy.TILE_READ_ERROR, "Couldn't load this tile")
        XCTAssertEqual(HubCopy.NO_INSULIN, "No insulin doses recorded in this period.")
        XCTAssertEqual(HubCopy.RECORD_INSULIN, "Record insulin")
        XCTAssertEqual(HubCopy.NO_CARBS, "No carbohydrate entries recorded in this period.")
        XCTAssertEqual(HubCopy.ADD_FOOD, "Add food")
        XCTAssertEqual(HubCopy.NO_LABS, "No results recorded in this period.")
        XCTAssertEqual(HubCopy.ADD_LABS, "Add lab results")
        XCTAssertEqual(HubCopy.NO_DOCUMENTS, "No documents linked to this condition.")
        XCTAssertEqual(HubCopy.LINK_DOCUMENT, "Link a document")
        XCTAssertEqual(HubCopy.NO_NUMERIC_LABS, "No numeric results are available to chart in this period.")
        XCTAssertEqual(HubCopy.DOCUMENT_NEEDS_CONDITION, "This dashboard has no linked condition for its documents.")
        XCTAssertEqual(HubCopy.VIEW_PERSON, "View {person}'s record")
        XCTAssertEqual(HubCopy.ACTION_PERSON, "{action} for {person}")
        XCTAssertEqual(HubCopy.HELP_BUILDER, "When dashboard building is available and you can edit this person's records, you can start from a condition template or customize the available tiles.")
        XCTAssertEqual(HubCopy.HELP_TEMPLATES, "Supported ongoing conditions can provide a dashboard from a template.")
        XCTAssertEqual(HubCopy.HELP_CATEGORY, "View recorded dashboards and, when available, customize their tiles.")
        XCTAssertEqual(HubCopy.TRIGGER_WINDOW, "Trigger analysis uses the last 180 days; the selected hub window does not apply.")
        XCTAssertEqual(HubCopy.STAND_WINDOW, "Stand-test summary uses all recorded tests; the selected hub window does not apply.")
        XCTAssertEqual(HubCopy.ARCHIVE_INTRO, "Saved dashboards as they were when this archive was made.")
        XCTAssertEqual(HubCopy.ARCHIVE_EMPTY, "No saved dashboards in this archive.")
    }
}


extension TwinLogicTests {
    // Byte-identical NEXT_DUE_VECTORS in tests/test_dose_schedule.py, doseSchedule.test.ts, TwinLogicTest.kt.
    func testNextDueSharedVectors() throws {
        let raw = #"""
[
{"id":"N1","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"at":"2026-09-07T08:00:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-09-14","time":"08:00"},"handled_on":"2026-09-07"},
{"id":"N1-end","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":"2026-09-13","at":"2026-09-07T08:00:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"finished"},"handled_on":"2026-09-07"},
{"id":"N2","schedule":{"pattern":"weekdays","every":1,"weekdays":[0,2,4],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"at":"2026-09-08T06:00:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-09-09","time":"08:00"},"handled_on":"2026-09-08"},
{"id":"N3","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":null,"label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"at":"2026-09-07T12:00:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-09-07","time":null},"handled_on":"2026-09-07"},
{"id":"N3-handled","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":null,"label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"at":"2026-09-07T12:00:00Z","handled_today":1,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-09-14","time":null},"handled_on":"2026-09-07"},
{"id":"weekday-anchor-1","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"20:00","label":null},{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"at":"2026-09-07T06:00:00Z","handled_today":1,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-09-07","time":"20:00"},"handled_on":"2026-09-07"},
{"id":"weekday-anchor-2","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"20:00","label":null},{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"at":"2026-09-07T06:00:00Z","handled_today":2,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-09-14","time":"08:00"},"handled_on":"2026-09-07"},
{"id":"N5","schedule":{"pattern":"interval","every":366,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":"2027-09-08","at":"2026-09-08T12:00:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2027-09-08","time":"08:00"},"handled_on":"2026-09-08"},
{"id":"Z1-spring","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"01:30","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-01-01","ended_on":null,"at":"2026-03-29T01:15:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-03-29","time":"01:30"},"due_at":"2026-03-29T01:30:00Z","handled_on":"2026-03-29"},
{"id":"Z1-fold-first","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"01:30","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-01-01","ended_on":null,"at":"2026-10-25T00:15:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-10-25","time":"01:30"},"due_at":"2026-10-25T00:30:00Z","handled_on":"2026-10-25"},
{"id":"Z1-fold-second","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"01:30","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-01-01","ended_on":null,"at":"2026-10-25T01:15:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-10-26","time":"01:30"},"due_at":"2026-10-26T01:30:00Z","handled_on":"2026-10-25"},
{"id":"Z2","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Asia/Kathmandu"},"started_on":"2026-09-07","ended_on":null,"at":"2026-09-06T18:30:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-09-07","time":"08:00"},"due_at":"2026-09-07T02:15:00Z","handled_on":"2026-09-07"},
{"id":"Z2-unknown","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Unknown/Zone"},"started_on":"2026-09-07","ended_on":null,"at":"2026-09-07T07:15:00Z","handled_today":0,"legacy_zone":"Asia/Kathmandu","expected":{"state":"scheduled","on":"2026-09-07","time":"08:00"},"due_at":"2026-09-07T08:00:00Z","handled_on":"2026-09-07"},
{"id":"equality","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"at":"2026-09-07T07:00:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-09-07","time":"08:00"},"handled_on":"2026-09-07"},
{"id":"legacy-zone","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":null},"started_on":"2026-09-07","ended_on":null,"at":"2026-09-06T18:30:00Z","handled_today":0,"legacy_zone":"Asia/Kathmandu","expected":{"state":"scheduled","on":"2026-09-07","time":"08:00"},"handled_on":"2026-09-07"},
{"id":"future-start","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-15","ended_on":null,"at":"2026-09-07T06:00:00Z","handled_today":2,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-09-21","time":"08:00"},"handled_on":"2026-09-07"},
{"id":"ended","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":"2026-09-07","at":"2026-09-08T06:00:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"finished"},"handled_on":"2026-09-08"},
{"id":"PRN","schedule":{"pattern":"as_needed","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"at":"2026-09-08T06:00:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"as_needed"},"handled_on":"2026-09-08"},
{"id":"future-course","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2028-01-01","ended_on":null,"at":"2026-09-08T06:00:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2028-01-03","time":"08:00"},"handled_on":"2026-09-08"},
{"id":"Z1-spring-instant-order","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"01:30","label":null},{"time":"02:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-01-01","ended_on":null,"at":"2026-03-29T00:30:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-03-29","time":"02:00"},"due_at":"2026-03-29T01:00:00Z","handled_on":"2026-03-29"},
{"id":"Z1-spring-capacity-order","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"01:30","label":null},{"time":"02:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-01-01","ended_on":null,"at":"2026-03-29T00:30:00Z","handled_today":1,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-03-29","time":"02:00"},"due_at":"2026-03-29T01:00:00Z","handled_on":"2026-03-29"},
{"id":"Z1-fold-equality","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"01:30","label":null},{"time":"02:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-01-01","ended_on":null,"at":"2026-10-25T00:30:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-10-25","time":"01:30"},"due_at":"2026-10-25T00:30:00Z","handled_on":"2026-10-25"},
{"id":"Z1-fold-after-first","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"01:30","label":null},{"time":"02:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-01-01","ended_on":null,"at":"2026-10-25T00:45:00Z","handled_today":0,"legacy_zone":"UTC","expected":{"state":"scheduled","on":"2026-10-25","time":"02:00"},"due_at":"2026-10-25T02:00:00Z","handled_on":"2026-10-25"},
{"id":"legacy-server-next-day","schedule":{"pattern":"weekdays","every":1,"weekdays":[6],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-06","slots":[{"time":null,"label":null}],"remind":false,"tz":null},"started_on":"2026-09-01","ended_on":null,"at":"2026-09-07T00:30:00Z","handled_today":0,"legacy_zone":"America/Los_Angeles","handled_on":"2026-09-07","expected":{"state":"none"}},
{"id":"legacy-unknown-count-day","schedule":{"pattern":"weekdays","every":1,"weekdays":[6],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-06","slots":[{"time":null,"label":null}],"remind":false,"tz":null},"started_on":"2026-09-01","ended_on":null,"at":"2026-09-07T00:30:00Z","handled_today":0,"legacy_zone":"America/Los_Angeles","handled_on":null,"expected":{"state":"none"}},
{"id":"legacy-exact-count-day","schedule":{"pattern":"weekdays","every":1,"weekdays":[6],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-06","slots":[{"time":null,"label":null}],"remind":false,"tz":null},"started_on":"2026-09-01","ended_on":null,"at":"2026-09-07T00:30:00Z","handled_today":1,"legacy_zone":"America/Los_Angeles","handled_on":"2026-09-06","expected":{"state":"scheduled","on":"2026-09-13","time":null}},
{"id":"zoned-exact-count-day","schedule":{"pattern":"weekdays","every":1,"weekdays":[6],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-06","slots":[{"time":null,"label":null}],"remind":false,"tz":"America/Los_Angeles"},"started_on":"2026-09-01","ended_on":null,"at":"2026-09-07T00:30:00Z","handled_today":1,"legacy_zone":"America/Los_Angeles","handled_on":"2026-09-06","expected":{"state":"scheduled","on":"2026-09-13","time":null}},
{"id":"zoned-wrong-count-day","schedule":{"pattern":"weekdays","every":1,"weekdays":[6],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-06","slots":[{"time":null,"label":null}],"remind":false,"tz":"America/Los_Angeles"},"started_on":"2026-09-01","ended_on":null,"at":"2026-09-07T00:30:00Z","handled_today":0,"legacy_zone":"America/Los_Angeles","handled_on":"2026-09-07","expected":{"state":"none"}}
]
"""#
        struct Vector: Decodable {
            let id: String; let schedule: DoseScheduleDto; let started_on: String?; let ended_on: String?
            let at: String; let handled_today: Int; let legacy_zone: String; let expected: NextDue; let due_at: String?; let handled_on: String?
        }
        for v in try JSONDecoder().decode([Vector].self, from: Data(raw.utf8)) {
            let at = ISO8601DateFormatter().date(from: v.at)!
            let result = nextDue(v.schedule, v.started_on, v.ended_on,
                at, v.handled_today, v.legacy_zone, v.handled_on)
            XCTAssertEqual(result, v.expected, v.id)
            if let expected = v.due_at {
                XCTAssertEqual(doseDueAt(result.on!, result.time!, v.schedule.tz ?? v.legacy_zone), ISO8601DateFormatter().date(from: expected)!, v.id)
            }
        }
    }
}


extension TwinLogicTests {
    func testNextDueWithholdsUnknownCurrentHistory() {
        var row = SupplementOut(id: "example", member_id: "person", name: "Fictional medication")
        row.frequency = "weekly"; row.started_on = "2026-09-07"; row.active = true
        row.schedule = DoseScheduleDto(pattern: "weekdays", weekdays: [0], anchor_date: "2026-09-07",
            slots: [DoseSlotDto(time: nil)], tz: "Europe/London")
        let at = ISO8601DateFormatter().date(from: "2026-09-07T06:00:00Z")!
        XCTAssertNil(regimenNextDueLabel(row, nil, at))
        XCTAssertTrue(regimenNextDueLabel(row, 0, at)?.hasPrefix("Next due:") == true)
    }
}

extension TwinLogicTests {
    // Byte-identical TIMING_VECTORS in tests/test_dose_schedule.py, doseSchedule.test.ts, TwinLogicTest.kt.
    func testTimingSharedVectors() throws {
        let raw = #"""
[
{"id":"T1","slots":[{"time":"08:00","label":null}],"remind":false,"op":"label","index":0,"value":"night","expected":{"slots":[{"time":"21:00","label":"night"}],"remind":false,"conflicts":[],"problem":null,"announcement":"Time set to 21:00 for ‘At night’."}},
{"id":"T2","slots":[{"time":"09:15","label":"with_breakfast"}],"remind":false,"op":"label","index":0,"value":"night","expected":{"slots":[{"time":"21:00","label":"night"}],"remind":false,"conflicts":[],"problem":null,"announcement":"Time set to 21:00 for ‘At night’."}},
{"id":"T3","slots":[{"time":"22:00","label":"bedtime"}],"remind":false,"op":"label","index":0,"value":null,"expected":{"slots":[{"time":"22:00","label":null}],"remind":false,"conflicts":[],"problem":null,"announcement":null}},
{"id":"T4","slots":[{"time":"21:00","label":"night"}],"remind":false,"op":"time","index":0,"value":"08:00","expected":{"slots":[{"time":"08:00","label":"night"}],"remind":false,"conflicts":[{"slot_index":0,"label":"night","time":"08:00","default_time":"21:00"}],"problem":"Check timing: ‘At night’ is saved with 08:00.","announcement":null}},
{"id":"T4-time-only","slots":[{"time":"08:00","label":"night"}],"remind":false,"op":"time_only","index":0,"value":"08:00","expected":{"slots":[{"time":"08:00","label":null}],"remind":false,"conflicts":[],"problem":null,"announcement":null}},
{"id":"T4-label-time","slots":[{"time":"08:00","label":"night"}],"remind":false,"op":"label_time","index":0,"value":"night","expected":{"slots":[{"time":"21:00","label":"night"}],"remind":false,"conflicts":[],"problem":null,"announcement":null}},
{"id":"T5","slots":[{"time":"08:00","label":null},{"time":"21:00","label":null}],"remind":false,"op":"label","index":0,"value":"night","expected":{"slots":[{"time":"21:00","label":"night"},{"time":"21:00","label":null}],"remind":false,"conflicts":[],"problem":"Each time can only be used once.","announcement":"Time set to 21:00 for ‘At night’."}},
{"id":"T5-precedence","slots":[{"time":"08:00","label":"night"},{"time":"09:00","label":null}],"remind":false,"op":"time","index":1,"value":"08:00","expected":{"slots":[{"time":"08:00","label":"night"},{"time":"08:00","label":null}],"remind":false,"conflicts":[{"slot_index":0,"label":"night","time":"08:00","default_time":"21:00"}],"problem":"Each time can only be used once.","announcement":null}},
{"id":"T8","slots":[{"time":null,"label":"with_breakfast"},{"time":null,"label":"with_breakfast"}],"remind":false,"op":"remind","index":0,"value":true,"expected":{"slots":[{"time":"08:00","label":"with_breakfast"},{"time":"08:00","label":"with_breakfast"}],"remind":true,"conflicts":[],"problem":"Each time can only be used once.","announcement":null}},
{"id":"T9-use-default","slots":[{"time":"08:00","label":null},{"time":"12:00","label":null}],"remind":false,"op":"label_time","index":0,"value":"night","expected":{"slots":[{"time":"21:00","label":"night"},{"time":"12:00","label":null}],"remind":false,"conflicts":[],"problem":null,"announcement":null}},
{"id":"T9-keep-time","slots":[{"time":"08:00","label":"night"},{"time":"12:00","label":null}],"remind":false,"op":"time_only","index":0,"value":"08:00","expected":{"slots":[{"time":"08:00","label":null},{"time":"12:00","label":null}],"remind":false,"conflicts":[],"problem":null,"announcement":null}},
{"id":"U1","slots":[{"time":"21:00","label":"dawn"}],"remind":false,"op":"time","index":0,"value":"21:00","expected":{"slots":[{"time":"21:00","label":"dawn"}],"remind":false,"conflicts":[],"problem":null,"announcement":null}},
{"id":"R1","slots":[{"time":"08:00","label":null},{"time":"12:00","label":null}],"remind":false,"op":"target","index":0,"value":"08:00","expected":{"target":0}},
{"id":"R2","slots":[{"time":"12:00","label":null},{"time":"08:00","label":null}],"remind":false,"op":"target","index":0,"value":"08:00","expected":{"target":1}},
{"id":"R3","slots":[{"time":"08:00","label":null},{"time":"12:00","label":null}],"remind":false,"op":"target","index":0,"value":"09:00","expected":{"target":null}},
{"id":"R4","slots":[{"time":"08:00","label":null},{"time":"12:00","label":null}],"remind":false,"op":"target","index":2,"value":"08:00","expected":{"target":null}}
]
"""#
        enum Value: Decodable, Equatable {
            case string(String), bool(Bool), null
            init(from decoder: Decoder) throws {
                let c = try decoder.singleValueContainer()
                if c.decodeNil() { self = .null }
                else if let b = try? c.decode(Bool.self) { self = .bool(b) }
                else { self = .string(try c.decode(String.self)) }
            }
            var string: String? { if case let .string(s) = self { return s }; return nil }
        }
        struct Conflict: Decodable { let slot_index: Int; let label: String; let time: String; let default_time: String }
        struct Expected: Decodable {
            let slots: [DoseSlotDto]?; let remind: Bool?; let conflicts: [Conflict]?
            let problem: String?; let announcement: String?; let target: Int?
        }
        struct Vector: Decodable {
            let id: String; let slots: [DoseSlotDto]; let remind: Bool; let op: String
            let index: Int; let value: Value; let expected: Expected
        }
        for v in try JSONDecoder().decode([Vector].self, from: Data(raw.utf8)) {
            let s = sched("daily", v.slots, remind: v.remind)
            if v.op == "target" {
                XCTAssertEqual(refusalSlotIndex(s.slots, v.index, v.value.string ?? ""), v.expected.target, v.id)
                continue
            }
            let after: DoseScheduleDto
            switch v.op {
            case "label": after = setSlotLabel(s, v.index, v.value.string)
            case "time": after = setSlotTime(s, v.index, v.value.string)
            case "remind": after = setRemind(s, v.value == .bool(true))
            case "time_only": after = timingUseTimeOnly(s, v.index, v.value.string ?? "")
            default: after = timingUseLabelTime(s, v.index, v.value.string ?? "")
            }
            XCTAssertEqual(after.slots, v.expected.slots, v.id)
            XCTAssertEqual(after.remind, v.expected.remind, v.id)
            XCTAssertEqual(timingConflicts(after), (v.expected.conflicts ?? []).map {
                TimingConflict(slot_index: $0.slot_index, label: $0.label, time: $0.time, default_time: $0.default_time)
            }, v.id)
            XCTAssertEqual(scheduleProblem(after), v.expected.problem, v.id)
            let announcement = v.op == "label" ? v.value.string.map(labelTimeAnnouncement) : nil
            XCTAssertEqual(announcement, v.expected.announcement, v.id)
        }
    }

    // A refusal stays pending only while it still names a slot of the draft.
    func testPendingRefusalReleasesOnceTheDraftNoLongerMapsIt() {
        let refusal = ScheduleTimingRefusal(code: "schedule_label_time_conflict", message: "m", slot_index: 0,
                                            label: "night", time: "08:00", default_time: "21:00")
        let draft = sched("daily", [slot("08:00"), slot("12:00")])
        XCTAssertEqual(pendingRefusal(refusal, draft), refusal)
        XCTAssertNil(pendingRefusal(refusal, setSlotTime(draft, 0, "07:00"))) // hand-edited Time 1
        XCTAssertNil(pendingRefusal(refusal, removeSlot(draft, 0)))
        XCTAssertNil(pendingRefusal(refusal, setPattern(draft, "as_needed", "2026-09-07")))
        XCTAssertNil(pendingRefusal(nil, draft))
    }

    func testTimingRefusalDecodesOnlyTheTypedDetail() {
        let wire = #"{"detail":{"code":"schedule_label_time_conflict","message":"Check timing: ‘At night’ is saved with 08:00.","slot_index":0,"label":"night","time":"08:00","default_time":"21:00"}}"#
        XCTAssertEqual(scheduleTimingRefusalFromBody(Data(wire.utf8)), ScheduleTimingRefusal(
            code: "schedule_label_time_conflict", message: "Check timing: ‘At night’ is saved with 08:00.",
            slot_index: 0, label: "night", time: "08:00", default_time: "21:00"))
        for broken in [
            wire.replacingOccurrences(of: "schedule_label_time_conflict", with: "regimen_class_invalid"),
            wire.replacingOccurrences(of: #""slot_index":0"#, with: #""slot_index":"0""#),
            wire.replacingOccurrences(of: #""label":"night""#, with: #""label":"dawn""#),
            #"{"detail":"Check timing"}"#,
            "<html>",
        ] {
            XCTAssertNil(scheduleTimingRefusalFromBody(Data(broken.utf8)), broken)
        }
        XCTAssertEqual(timingUseDefaultChoice("21:00"), "Use 21:00")
        XCTAssertEqual(timingKeepTimeChoice("08:00"), "Keep 08:00 without a label")
        XCTAssertEqual([TIMING_USE_TIME_ONLY, TIMING_KEEP_LABEL_TIME], ["Use time only", "Keep label time"])
        XCTAssertEqual(slotRemovalName(DoseSlotDto(time: "08:00", label: nil), 0), "Remove the 08:00 dose")
        XCTAssertEqual(slotRemovalName(DoseSlotDto(time: nil, label: nil), 1), "Remove dose 2")
    }
}

extension TwinLogicTests {
    // Byte-identical AVAILABILITY_VECTORS in tests/test_dose_schedule.py, doseSchedule.test.ts, TwinLogicTest.kt.
    func testAvailabilitySharedVectors() throws {
        let raw = #"""
[
{"id":"H1-1","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"as_of":"2026-09-07","window_start":"2026-08-09","expected":{"status":"waiting","minimum_days":3,"available_on":"2026-09-10"},"window":{"days":1,"expected":1}},
{"id":"H1-2","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null},{"time":"20:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"as_of":"2026-09-07","window_start":"2026-08-09","expected":{"status":"waiting","minimum_days":3,"available_on":"2026-09-09"},"window":{"days":1,"expected":2}},
{"id":"H1-3","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null},{"time":"14:00","label":null},{"time":"20:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"as_of":"2026-09-07","window_start":"2026-08-09","expected":{"status":"waiting","minimum_days":3,"available_on":"2026-09-09"},"window":{"days":1,"expected":3}},
{"id":"H2","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"as_of":"2026-09-07","window_start":"2026-08-09","expected":{"status":"waiting","minimum_days":15,"available_on":"2026-09-22"},"window":{"days":1,"expected":1}},
{"id":"H2-day15","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"as_of":"2026-09-21","window_start":"2026-08-23","expected":{"status":"available"},"window":{"days":15,"expected":3}},
{"id":"H3","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-08","ended_on":null,"as_of":"2026-09-08","window_start":"2026-08-10","expected":{"status":"waiting","minimum_days":21,"available_on":"2026-09-29"},"window":{"days":1,"expected":0}},
{"id":"H4-monthly","schedule":{"pattern":"monthly","every":1,"weekdays":[],"month_day":7,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"as_of":"2026-09-07","window_start":"2026-08-09","expected":{"status":"too_sparse"},"window":{"days":1,"expected":1}},
{"id":"H4-yearly","schedule":{"pattern":"monthly","every":12,"weekdays":[],"month_day":7,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"as_of":"2026-09-07","window_start":"2026-08-09","expected":{"status":"too_sparse"},"window":{"days":1,"expected":1}},
{"id":"H5-unknown-start","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":null,"ended_on":null,"as_of":"2026-09-07","window_start":"2026-08-09","expected":{"status":"start_unknown"},"window":{"days":0,"expected":0}},
{"id":"H5-prn","schedule":{"pattern":"as_needed","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"as_of":"2026-09-07","window_start":"2026-08-09","expected":null,"window":{"days":1,"expected":0}},
{"id":"H5-course","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":"2026-09-08","as_of":"2026-09-07","window_start":"2026-08-09","expected":{"status":"too_sparse"},"window":{"days":1,"expected":1}},
{"id":"H6-archive","schedule":{"pattern":"monthly","every":1,"weekdays":[],"month_day":7,"cycle_on":null,"cycle_off":null,"anchor_date":"2024-01-01","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2024-01-01","ended_on":null,"as_of":"2026-09-30","window_start":"2024-01-01","expected":{"status":"available"},"window":{"days":1004,"expected":33}},
{"id":"H6-live","schedule":{"pattern":"monthly","every":1,"weekdays":[],"month_day":7,"cycle_on":null,"cycle_off":null,"anchor_date":"2024-01-01","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2024-01-01","ended_on":null,"as_of":"2026-09-30","window_start":"2026-09-01","expected":{"status":"too_sparse"},"window":{"days":30,"expected":1}},
{"id":"H7","schedule":{"pattern":"weekdays","every":1,"weekdays":[0],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":null,"as_of":"2026-09-14","window_start":"2026-09-07","expected":{"status":"waiting","minimum_days":15,"available_on":"2026-09-22"},"window":{"days":8,"expected":2}},
{"id":"H8-start-after-end","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-20","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-20","ended_on":"2026-09-08","as_of":"2026-09-07","window_start":"2026-08-09","expected":{"status":"too_sparse"},"window":{"days":0,"expected":0}},
{"id":"H10-window-slides","schedule":{"pattern":"cycle","every":1,"weekdays":[],"month_day":null,"cycle_on":2,"cycle_off":27,"anchor_date":"2026-01-01","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-01-01","ended_on":null,"as_of":"2026-01-10","window_start":"2025-12-12","expected":{"status":"too_sparse"},"window":{"days":10,"expected":2}},
{"id":"H11-course-end","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-09-07","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2026-09-07","ended_on":"2026-09-09","as_of":"2026-09-07","window_start":"2026-08-09","expected":{"status":"waiting","minimum_days":3,"available_on":"2026-09-10"},"window":{"days":1,"expected":1}},
{"id":"H9-start-beyond-400","schedule":{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2028-01-01","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"},"started_on":"2028-01-01","ended_on":null,"as_of":"2026-09-07","window_start":"2026-08-09","expected":{"status":"too_sparse"},"window":{"days":0,"expected":0}}
]
"""#
        struct Window: Decodable { let days: Int; let expected: Int }
        struct Vector: Decodable {
            let id: String; let schedule: DoseScheduleDto; let started_on: String?; let ended_on: String?
            let as_of: String; let window_start: String?; let expected: AdherenceAvailabilityOut?; let window: Window
        }
        for v in try JSONDecoder().decode([Vector].self, from: Data(raw.utf8)) {
            XCTAssertEqual(adherenceAvailability(v.schedule, v.started_on, v.ended_on, v.as_of, v.window_start), v.expected, v.id)
            XCTAssertEqual(historyWindow(v.schedule, v.started_on, v.ended_on, v.window_start, v.as_of),
                           HistoryWindow(days: v.window.days, expected: v.window.expected), v.id)
        }
    }

    func testAdherenceHistoryCopyIsExact() {
        XCTAssertEqual(ADHERENCE_NO_HISTORY(AdherenceAvailabilityOut(status: "waiting", minimum_days: 15, available_on: "2026-09-21")),
                       "Not enough history yet — adherence appears after 15 days")
        XCTAssertEqual(ADHERENCE_NO_HISTORY(AdherenceAvailabilityOut(status: "too_sparse")),
                       "Not enough history yet — fewer than 3 doses are expected in this scoring period.")
        XCTAssertEqual(ADHERENCE_NO_HISTORY(AdherenceAvailabilityOut(status: "start_unknown")), "Add a start date to show adherence.")
        XCTAssertNil(ADHERENCE_NO_HISTORY(AdherenceAvailabilityOut(status: "available")))
        XCTAssertNil(ADHERENCE_NO_HISTORY(nil))
        XCTAssertEqual(ADHERENCE_NO_HISTORY(AdherenceAvailabilityOut(status: "waiting", minimum_days: 15, available_on: "2026-09-21"),
                                            HistoryWindow(days: 8, expected: 2)),
                       "Not enough history at export — this archive covers 8 days and 2 expected doses.")
        XCTAssertEqual(ADHERENCE_BUILDING, "Building history")
        XCTAssertEqual([AVAILABILITY_MIN_ACTIVE_DAYS, AVAILABILITY_MIN_EXPECTED_DOSES], [3, 3])
    }

    // A cached response without the field is worked out on the schedule's OWN day.
    func testHistoryFallbackUsesTheSchedulesOwnZoneDay() throws {
        var daily = SupplementOut(id: "s", member_id: "m", name: "N")
        daily.frequency = "daily"
        daily.started_on = "2026-09-07"
        daily.schedule = DoseScheduleDto(pattern: "daily", anchor_date: "2026-09-07",
                                         slots: [DoseSlotDto(time: "08:00", label: nil)], tz: "Europe/London")
        let at = try XCTUnwrap(ISO8601DateFormatter().date(from: "2026-09-08T23:30:00Z")) // 09-09 in London
        XCTAssertNil(regimenHistoryMessage(daily, "2026-09-08", now: at))
        daily.schedule?.tz = nil
        XCTAssertEqual(regimenHistoryMessage(daily, "2026-09-08", now: at), "Not enough history yet — adherence appears after 3 days")
    }

    func testSupplementOutDecodesAvailabilityAndOldCaches() throws {
        let old = try JSONDecoder().decode(SupplementOut.self, from: Data(#"{"id":"s","member_id":"m","name":"N"}"#.utf8))
        XCTAssertNil(old.adherence_availability)
        let fresh = try JSONDecoder().decode(SupplementOut.self, from: Data(
            #"{"id":"s","member_id":"m","name":"N","adherence_availability":{"status":"waiting","minimum_days":15,"available_on":"2026-09-21"}}"#.utf8))
        XCTAssertEqual(fresh.adherence_availability, AdherenceAvailabilityOut(status: "waiting", minimum_days: 15, available_on: "2026-09-21"))
    }
}

// Doctor-v1 report sections — twin of Android TwinLogicTest / web report.test.ts on
// tests/fixtures/report_sections_doctor_v1.json.
extension TwinLogicTests {
    // Independently literal (never read from the fixture).
    private var SAFE: [String] {
        ["profile", "records", "measurements", "labs", "supplements",
         "treatments", "lifestyle", "exercise", "sleep", "documents"]
    }

    func testReportAvailabilityMatchesTheServerMapAndNeverSendsAnOffSection() throws {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "report_sections_doctor_v1", withExtension: "json"))
        let fixture = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
        XCTAssertEqual(fixture["features"] as? [String: [String]], REPORT_SECTION_FEATURES)
        let cases = try XCTUnwrap(fixture["available"] as? [[String: Any]])
        for c in cases {
            let on = Set(try XCTUnwrap(c["on"] as? [String]))
            XCTAssertEqual(availableReportSections { on.contains($0) }, c["expected"] as? [String], c["name"] as? String ?? "")
        }
        // The builder's and link dialog's opening list on a default install never holds treatments.
        let defaultInstall = availableReportSections { $0 != "treatments" }
        XCTAssertEqual(initialReportSections(defaultInstall), SAFE.filter { $0 != "treatments" })
        // A saved template holding a now-off section never sends it.
        XCTAssertEqual(sendableReportSections(["treatments", "records"], defaultInstall), ["records"])
    }

    func testReportDefaultsExcludeEveryOptionalSection() {
        XCTAssertEqual(initialReportSections(REPORT_SECTIONS.map { $0.0 }), SAFE)
        XCTAssertEqual(initialReportSections(["profile"], []), [])
        XCTAssertEqual(initialReportSections(["records", "cycle"], ["cycle", "records"]), ["records"])
    }

    func testReportSectionRegistryMatchesTheSharedFixture() throws {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "report_sections_doctor_v1", withExtension: "json"))
        let fixture = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
        let sections = try XCTUnwrap(fixture["sections"] as? [[String: String]])
        XCTAssertEqual(sections.map { $0["key"] ?? "" }, REPORT_SECTIONS.map { $0.0 })
        XCTAssertEqual(sections.map { $0["label"] ?? "" }, REPORT_SECTIONS.map { $0.1 })
        XCTAssertEqual(REPORT_SECTIONS.filter { $0.0 == "treatments" }.count, 1)
        XCTAssertEqual(REPORT_SECTIONS.filter { $0.0 == "documents" }.count, 1)
        XCTAssertEqual(fixture["safe"] as? [String], SAFE)
        XCTAssertEqual(SAFE_REPORT_SECTIONS, SAFE)
        XCTAssertEqual(fixture["optional"] as? [String], OPTIONAL_REPORT_SECTIONS)
        XCTAssertEqual(fixture["sensitive"] as? [String], SENSITIVE_REPORT_SECTIONS)
        XCTAssertEqual(DEFAULT_OFF_REPORT_SECTIONS, ["hereditary", "nutrition", "assessments", "cycle", "triggers"])
        let cases = try XCTUnwrap(fixture["initial"] as? [[String: Any]])
        for c in cases {
            let available = try XCTUnwrap(c["available"] as? [String])
            let preset = c["preset"] as? [String]
            XCTAssertEqual(initialReportSections(available, preset), c["expected"] as? [String], c["name"] as? String ?? "")
        }
    }

    func testReportAsksForRelativesOnlyWhenRelativesArePresent() throws {
        let empty = try JSONDecoder().decode(ReportOut.self, from: Data(
            #"{"member_name":"Alex","generated_at":"2026-11-01T12:00:00Z","expires_at":"2026-11-15T12:00:00Z","hereditary":[]}"#.utf8))
        XCTAssertFalse(reportNeedsHereditaryAcknowledgment(empty))
        let populated = try JSONDecoder().decode(ReportOut.self, from: Data(
            #"{"member_name":"Alex","generated_at":"2026-11-01T12:00:00Z","expires_at":"2026-11-15T12:00:00Z","hereditary":[{"title":"Familial condition","relative_id":"relative-fixture","relation":"Parent","degree":1}]}"#.utf8))
        XCTAssertTrue(reportNeedsHereditaryAcknowledgment(populated))
    }

    // TWIN: web sleep.test.ts `sleepTargetMin` ↔ Android TwinLogicTest.kt — the stored target is
    // honoured only inside 240..840.
    func testSleepTargetReadsTheStoredValueInsideTheAllowedRangeElse8h() {
        func member(_ target: Int?) -> MemberDto { MemberDto(id: "m", display_name: "Alex", sleep_target_min: target) }
        XCTAssertEqual(480, sleepTargetMin(nil), accuracy: 0)
        for bad in [nil, 0, 100, 239, 841, 900] as [Int?] {
            XCTAssertEqual(480, sleepTargetMin(member(bad)), accuracy: 0, "target \(String(describing: bad))")
        }
        XCTAssertEqual(420, sleepTargetMin(member(420)), accuracy: 0)
        XCTAssertEqual(240, sleepTargetMin(member(240)), accuracy: 0)
        XCTAssertEqual(840, sleepTargetMin(member(840)), accuracy: 0)
    }

    func testSleepDebtFollowsTheStoredTarget() {
        func night(_ day: String, _ minutes: Double) -> SleepEntryOut {
            SleepEntryOut(id: day, member_id: "m", night_of: day, duration_min: minutes, duration_basis: "reported")
        }
        let nights = [night("2026-10-01", 420), night("2026-10-02", 420)]
        XCTAssertEqual(120, sleepDebt(nights, 480)!, accuracy: 0)
        XCTAssertEqual(0, sleepDebt(nights, sleepTargetMin(MemberDto(id: "m", display_name: "Alex", sleep_target_min: 420)))!, accuracy: 0)
    }

    // TWIN: web archiveImport.test.ts ↔ Android TwinLogicTest.kt.
    func testImportSummary() {
        XCTAssertEqual("Imported 3 items", importSummary(["members": 1, "records": 2]))
        XCTAssertEqual(
            "Imported 1 item. Reminders are off for 1 copied medication or supplement, because this family already gets the same ones.",
            importSummary(["members": 1, "duplicate_reminders_off": 1])
        )
        let leftOut = [
            "life_dates_skipped",
            "relationships_skipped",
            "schedule_zones_dropped",
            "schedules_unreadable",
            "duplicate_reminders_off",
            "record_document_links_dropped",
            "meal_photos_dropped_malware",
            "record_explanations_skipped_no_file",
        ]
        let text = importSummary(Dictionary(uniqueKeysWithValues: leftOut.map { ($0, 1) }))
        XCTAssertTrue(text.hasPrefix("Imported 0 items. Left out 1 impossible date and "), text)
    }

    // TWIN: web archiveImport.test.ts ↔ Android TwinLogicTest.kt.
    func testImportLeftOut() {
        func text(_ dates: Int, _ relationships: Int) -> String? {
            importLeftOut(["life_dates_skipped": dates, "relationships_skipped": relationships])
        }
        XCTAssertNil(text(0, 0))
        XCTAssertNil(importLeftOut(["members": 3]))
        XCTAssertEqual("Left out 1 impossible date.", text(1, 0))
        XCTAssertEqual("Left out 1 relationship that contradicts the family tree.", text(0, 1))
        XCTAssertEqual(
            "Left out 2 impossible dates and 3 relationships that contradict the family tree.", text(2, 3)
        )
        XCTAssertEqual(
            "1 medication or supplement schedule had an unknown time zone. Check its reminder times.",
            importLeftOut(["schedule_zones_dropped": 1])
        )
        XCTAssertEqual(
            "1 medication or supplement schedule couldn't be read. Set its times and reminders again.",
            importLeftOut(["schedules_unreadable": 1])
        )
        XCTAssertEqual(
            "Left out 1 impossible date. Reminders are off for 1 copied medication or supplement, because this family already gets the same ones.",
            importLeftOut(["life_dates_skipped": 1, "duplicate_reminders_off": 1])
        )
        XCTAssertEqual(
            "2 medication or supplement schedules had an unknown time zone. Check their reminder times. "
                + "2 medication or supplement schedules couldn't be read. Set their times and reminders again. "
                + "Reminders are off for 2 copied medications or supplements, because this family already gets the same ones.",
            importLeftOut([
                "schedule_zones_dropped": 2, "schedules_unreadable": 2, "duplicate_reminders_off": 2,
            ])
        )
    }
}
